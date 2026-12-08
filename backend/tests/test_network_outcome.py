"""F2b: the other bank's answer (pacs.002) is applied once, safely: completed, rejected with the money back,
or recorded without effect. Wrong, repeated and contradicting messages change nothing.

The HTTP endpoint and the parallel tests are F2c; result emails are F4b."""

import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import count
from zoneinfo import ZoneInfo

import pytest
from django.core.management import CommandError, call_command
from django.db import IntegrityError
from django.utils import timezone

from banking.models import Account, Transaction
from payments import network, reasons, rules
from payments.iso20022 import build_pacs002
from payments.models import Beneficiary, NetworkMessage, Transfer
from payments.services import create_transfer

DUBAI = ZoneInfo("Asia/Dubai")
EXTERNAL_IBAN = "AE070331234567890123456"
ids = count(1)


@pytest.fixture
def everyday(make_account, user):
    return make_account(user, balance="80000.00", nickname="Everyday")


@pytest.fixture
def payee(user):
    return Beneficiary.objects.create(
        owner=user, name="Fatima Noor", iban=EXTERNAL_IBAN, status="ACTIVE",
        activated_at=timezone.now() - timedelta(days=2),
    )  # fmt: skip


@pytest.fixture
def pay(user, everyday, payee):
    def make(amount="250.00", now=None, key=None):
        data = {"from_account": everyday.id, "beneficiary": payee.id, "amount": Decimal(amount)}
        transfer, _ = create_transfer(
            user, data, idempotency_key=key or str(uuid.uuid4()), now=now or timezone.now()
        )
        return transfer

    return make


def answer(transfer, status="ACSC", reason="", msg_id=None, now=None, **changes):
    xml = build_pacs002(
        transfer,
        msg_id=msg_id or f"OTHR-{next(ids)}",
        created_at=(now or timezone.now()),
        status=status,
        reason=reason,
    )
    for old, new in changes.items():
        xml = xml.replace(old.encode(), new.encode())
    return xml


def deliver(xml, now=None):
    return network.receive_pacs002(xml, received_by="test", now=now or timezone.now())


def balance(account) -> Decimal:
    account.refresh_from_db()
    return account.balance


def refunds():
    return Transaction.objects.filter(category="REFUND")


# ---------- US-2.1 accepted ----------


@pytest.mark.parametrize("status", ["ACSC", "ACCC"])
def test_an_accepted_payment_completes_and_no_money_moves(pay, everyday, status):
    transfer = pay()
    before = balance(everyday)
    result = deliver(answer(transfer, status))
    transfer.refresh_from_db()
    assert (result.outcome, transfer.status) == ("applied", "COMPLETED")
    assert balance(everyday) == before and not refunds().exists()
    message = NetworkMessage.objects.get(direction="IN")
    assert (message.outcome, message.tx_status, message.transfer) == ("APPLIED", status, transfer)


def test_credited_after_settled_changes_nothing_and_is_not_flagged(pay):
    transfer = pay()
    deliver(answer(transfer, "ACSC"))
    assert deliver(answer(transfer, "ACCC")).outcome == "no_effect"
    assert NetworkMessage.objects.filter(outcome="FLAGGED").count() == 0


@pytest.mark.parametrize("status", ["ACTC", "ACCP", "ACSP", "ACWP", "PDNG"])
def test_an_interim_status_is_recorded_and_the_payment_stays_pending(pay, status):
    transfer = pay()
    result = deliver(answer(transfer, status))
    transfer.refresh_from_db()
    assert (result.outcome, transfer.status) == ("noted", "PENDING")
    assert NetworkMessage.objects.get(direction="IN").tx_status == status


# ---------- US-2.2 rejected ----------


def test_a_rejection_gives_the_whole_amount_back_once(pay, everyday):
    transfer = pay("250.00")
    before = balance(everyday)
    result = deliver(answer(transfer, "RJCT", "AC04"))
    transfer.refresh_from_db()
    assert (result.outcome, transfer.status, transfer.reason_code) == ("applied", "REJECTED", "AC04")
    assert transfer.rejection_cause == "OTHER"
    assert balance(everyday) == before + Decimal("250.00")
    refund = refunds().get()
    assert transfer.refund == refund and refund.reference == f"{transfer.reference}R"
    assert (refund.account, refund.direction, refund.amount) == (everyday, "CREDIT", Decimal("250.00"))
    assert refund.balance_after == before + Decimal("250.00")


def test_the_daily_limit_comes_back_when_a_payment_is_rejected(auth_api, pay, everyday, payee):
    pay("30000.00")
    rejected = pay("20000.00")
    deliver(answer(rejected, "RJCT", "AC01"))

    def send(amount):
        body = {"from_account": everyday.id, "beneficiary": payee.id, "amount": amount}
        return auth_api.post("/api/transfers/", body, format="json", HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()))

    assert send("20000.00").status_code == 201
    assert send("0.01").json()["code"] == "daily_limit_exceeded"


def test_the_new_payee_limit_comes_back_too(user, everyday, payee):
    Beneficiary.objects.filter(pk=payee.pk).update(activated_at=timezone.now() - timedelta(hours=1))
    payee.refresh_from_db()
    data = {"from_account": everyday.id, "beneficiary": payee.id, "amount": Decimal("10000.00")}
    first, _ = create_transfer(user, data, idempotency_key="a", now=timezone.now())
    deliver(answer(first, "RJCT", "AC01"))
    again, _ = create_transfer(user, data, idempotency_key="b", now=timezone.now())
    assert again.status == "PENDING"


def test_a_rejection_after_midnight_leaves_todays_allowance_alone(user, pay, everyday):
    yesterday = datetime(2026, 12, 7, 23, 59, tzinfo=DUBAI)
    today = datetime(2026, 12, 8, 0, 1, tzinfo=DUBAI)
    transfer = pay("250.00", now=yesterday)
    assert rules.sent_today(user, today) == 0
    deliver(answer(transfer, "RJCT", "AC04", now=today), now=today)
    assert rules.sent_today(user, today) == 0 and refunds().count() == 1


def test_a_rejection_reaches_an_account_frozen_since(pay, everyday):
    transfer = pay("250.00")
    Account.objects.filter(pk=everyday.pk).update(status="FROZEN")
    before = balance(everyday)
    deliver(answer(transfer, "RJCT", "AC04"))
    everyday.refresh_from_db()
    assert everyday.balance == before + Decimal("250.00") and everyday.status == "FROZEN"


def test_repeating_the_request_returns_the_rejected_payment(auth_api, everyday, payee):
    body = {"from_account": everyday.id, "beneficiary": payee.id, "amount": "250.00"}
    first = auth_api.post("/api/transfers/", body, format="json", HTTP_IDEMPOTENCY_KEY="same-key")
    deliver(answer(Transfer.objects.get(pk=first.json()["id"]), "RJCT", "AC04"))
    again = auth_api.post("/api/transfers/", body, format="json", HTTP_IDEMPOTENCY_KEY="same-key")
    assert again["Idempotent-Replayed"] == "true" and again.json()["status"] == "REJECTED"
    assert Transfer.objects.count() == 1 and refunds().count() == 1


def test_an_old_payment_to_a_novabank_iban_with_no_account_is_refunded(user, everyday):
    debit = Transaction.objects.create(
        account=everyday, direction="DEBIT", category="TRANSFER_OUT", amount=Decimal("5.00"),
        balance_after=everyday.balance, description="Transfer", reference="TRFOLD999D",
        created_at=timezone.now(),
    )  # fmt: skip
    transfer = Transfer.objects.create(
        owner=user,
        reference="TRFOLD999",
        kind="LOCAL",
        status="PENDING",
        from_account=everyday,
        creditor_name="Nobody",
        creditor_iban="AE650999999999999999999",
        amount=Decimal("5.00"),
        idempotency_key="old",
        request_fingerprint="x",
        debit=debit,
        created_at=timezone.now(),
    )  # fmt: skip  (made before 1.2.3 refused such IBANs)
    before = balance(everyday)
    assert deliver(answer(transfer, "RJCT", "AC01")).outcome == "applied"
    assert balance(everyday) == before + Decimal("5.00")


# ---------- causes: one table, decided once ----------

SYSTEM = "AB05 AB06 AB07 AB08 AB09 AB10 AG09 AG10 AG11 AG02 FF01 AM05 AM23 DNOR BE04 RC01".split()
OTHER = "AC01 AC04 AC06 AG01 CNOR MD07 MS02 RR01 RR02 RR03 RR04 MS03".split()


@pytest.mark.parametrize("code", SYSTEM + OTHER + ["ZZ99"])
def test_every_listed_code_has_the_bas_cause_and_others_are_unclassified(code):
    expected = "SYSTEM" if code in SYSTEM else "OTHER" if code in OTHER else "UNCLASSIFIED"
    assert reasons.classify(code) == expected


@pytest.mark.parametrize(
    ("cause", "code", "shown"),
    [
        ("OTHER", "AC01", "account_not_found"),
        ("OTHER", "AC04", "account_closed"),
        ("OTHER", "AC06", "account_blocked"),
        ("SYSTEM", "AB08", "technical_problem"),
        ("SYSTEM", "BE04", "technical_problem"),
        ("OTHER", "RR04", "not_accepted"),
        ("OTHER", "MS03", "not_accepted"),
        ("UNCLASSIFIED", "ZZ99", "not_accepted"),
    ],
)
def test_customers_see_one_of_five_neutral_reasons(cause, code, shown):
    assert reasons.customer_reason(cause, code) == shown


def test_a_technical_rejection_is_stored_as_a_system_failure(pay):
    transfer = pay()
    deliver(answer(transfer, "RJCT", "AB08"))
    transfer.refresh_from_db()
    shown = reasons.customer_reason(transfer.rejection_cause, transfer.reason_code)
    assert (transfer.rejection_cause, shown) == ("SYSTEM", "technical_problem")


def test_an_unknown_reason_still_gives_the_money_back_and_is_unclassified(pay, everyday):
    transfer = pay("250.00")
    before = balance(everyday)
    deliver(answer(transfer, "RJCT", "ZZ99"))
    transfer.refresh_from_db()
    assert (transfer.status, transfer.rejection_cause) == ("REJECTED", "UNCLASSIFIED")
    assert balance(everyday) == before + Decimal("250.00")


# ---------- US-2.3 wrong or repeated messages are harmless ----------


def test_the_same_message_twice_has_one_effect(pay, everyday):
    transfer = pay("250.00")
    xml = answer(transfer, "RJCT", "AC04")
    before = balance(everyday)
    assert deliver(xml).outcome == "applied"
    again = deliver(xml)
    assert (again.outcome, again.code) == ("duplicate", None)
    assert balance(everyday) == before + Decimal("250.00") and refunds().count() == 1
    assert NetworkMessage.objects.filter(direction="IN").count() == 1


@pytest.mark.parametrize(
    ("first", "then"), [(("ACSC", ""), ("RJCT", "AC04")), (("RJCT", "AC04"), ("ACSC", ""))]
)
def test_the_opposite_result_after_a_final_one_is_flagged_and_changes_nothing(pay, everyday, first, then):
    transfer = pay()
    deliver(answer(transfer, *first))
    transfer.refresh_from_db()
    status, before = transfer.status, balance(everyday)
    result = deliver(answer(transfer, *then))
    transfer.refresh_from_db()
    assert (result.outcome, result.code) == ("flagged", "contradicts_final_status")
    assert transfer.status == status and balance(everyday) == before and refunds().count() <= 1
    assert NetworkMessage.objects.filter(outcome="FLAGGED").count() == 1


@pytest.mark.parametrize("first", [("ACSC", ""), ("RJCT", "AC04")])
def test_an_interim_status_after_a_final_one_has_no_effect(pay, first):
    transfer = pay()
    deliver(answer(transfer, *first))
    assert deliver(answer(transfer, "ACSP")).outcome == "no_effect"
    assert not NetworkMessage.objects.filter(outcome="FLAGGED").exists()


def test_a_second_rejection_on_the_other_side_of_system_failure_is_flagged(pay, everyday):
    transfer = pay()
    deliver(answer(transfer, "RJCT", "AC04"))
    before = balance(everyday)
    same_side = deliver(answer(transfer, "RJCT", "AC01"))
    other_side = deliver(answer(transfer, "RJCT", "AB08"))
    assert same_side.outcome == "no_effect"
    assert (other_side.outcome, other_side.code) == ("flagged", "reason_conflict")
    transfer.refresh_from_db()
    assert transfer.reason_code == "AC04" and balance(everyday) == before and refunds().count() == 1


def test_an_unknown_status_is_flagged_and_the_payment_stays_pending(pay):
    transfer = pay()
    result = deliver(answer(transfer, "ZZZZ"))
    transfer.refresh_from_db()
    assert (result.outcome, result.code, transfer.status) == ("flagged", "unknown_status", "PENDING")


def test_a_message_id_used_again_with_other_content_is_refused(pay, everyday):
    transfer = pay()
    deliver(answer(transfer, "ACSP", msg_id="OTHR-SAME"))
    result = deliver(answer(transfer, "RJCT", "AC04", msg_id="OTHR-SAME"))
    transfer.refresh_from_db()
    assert (result.outcome, result.code, transfer.status) == ("refused", "msg_id_reused", "PENDING")
    assert not refunds().exists()


def own_transfer(user, everyday, make_account):
    savings = make_account(user, type="SAVINGS")
    data = {"from_account": everyday.id, "to_account": savings.id, "amount": Decimal("1.00")}
    return create_transfer(user, data, idempotency_key="own", now=timezone.now())[0]


@pytest.mark.parametrize(
    "case",
    ["unknown-uetr", "own-account-uetr", "other-end-to-end-id", "other-original-message", "not-a-pacs008"],
)
def test_a_message_that_matches_no_payment_to_another_bank_is_refused(
    case, pay, user, everyday, make_account
):
    transfer = pay()
    if case == "unknown-uetr":
        xml = answer(transfer, **{str(transfer.uetr): str(uuid.uuid4())})
    elif case == "own-account-uetr":
        xml = answer(own_transfer(user, everyday, make_account))
    elif case == "other-end-to-end-id":
        xml = answer(transfer, **{f"<OrgnlEndToEndId>{transfer.reference}": "<OrgnlEndToEndId>TRFOTHER"})
    elif case == "other-original-message":
        xml = answer(transfer, **{f"<OrgnlMsgId>MSG-{transfer.reference}": "<OrgnlMsgId>MSG-OTHER"})
    else:
        xml = answer(transfer, **{"pacs.008.001.08": "pacs.028.001.07"})
    result = deliver(xml)
    assert (result.outcome, result.code) == ("refused", "unknown_payment")
    assert Transfer.objects.get(pk=transfer.pk).status == "PENDING"
    assert NetworkMessage.objects.get(direction="IN").outcome == "REFUSED"


@pytest.mark.parametrize("case", ["rjct-without-reason", "doctype", "too-large"])
def test_a_bad_message_is_refused_and_kept_for_review(pay, case):
    transfer = pay()
    xml = answer(transfer, "RJCT") if case == "rjct-without-reason" else answer(transfer)
    if case == "doctype":
        xml = xml.replace(b"<Document", b"<!DOCTYPE d><Document", 1)
    if case == "too-large":
        xml = xml + b"<!--" + b"x" * 70_000 + b"-->"
    result = deliver(xml)
    assert result.outcome == "refused" and result.code in {"message_invalid", "too_large"}
    assert Transfer.objects.get(pk=transfer.pk).status == "PENDING" and not refunds().exists()
    stored = NetworkMessage.objects.get(direction="IN")
    assert stored.outcome == "REFUSED" and stored.detail
    assert len(bytes(stored.body)) <= 64 * 1024  # an oversized body isn't kept


def test_a_crash_in_the_middle_of_a_rejection_leaves_nothing_and_a_redelivery_works(
    pay, everyday, monkeypatch
):
    transfer = pay("250.00")
    before = balance(everyday)
    xml = answer(transfer, "RJCT", "AC04")

    def crash(*args, **kwargs):
        raise RuntimeError("power cut")

    with monkeypatch.context() as patch:
        patch.setattr(network, "_store", crash)
        with pytest.raises(RuntimeError):
            deliver(xml)
    transfer.refresh_from_db()
    assert transfer.status == "PENDING" and balance(everyday) == before and not refunds().exists()
    assert deliver(xml).outcome == "applied"
    assert balance(everyday) == before + Decimal("250.00") and refunds().count() == 1


# ---------- the simulated other bank, by command ----------


def test_the_command_rejects_and_accepts_through_the_same_door(pay, everyday, capsys):
    rejected, accepted = pay("250.00"), pay("10.00")
    call_command("simulate_other_bank", rejected.reference, "--status", "RJCT", "--reason", "AC04")
    call_command("simulate_other_bank", accepted.reference, "--status", "ACSC")
    rejected.refresh_from_db()
    accepted.refresh_from_db()
    assert (rejected.status, accepted.status) == ("REJECTED", "COMPLETED")
    assert NetworkMessage.objects.filter(direction="IN", received_by__startswith="command:").count() == 2
    assert "applied" in capsys.readouterr().out


# ---------- found in review ----------


def test_a_message_id_already_used_for_another_payment_is_refused(pay, everyday):
    first, second = pay(), pay()
    deliver(answer(first, "ACSP", msg_id="OTHR-X"))
    before = balance(everyday)
    result = deliver(answer(second, "RJCT", "AC04", msg_id="OTHR-X"))
    second.refresh_from_db()
    assert (result.outcome, result.code, second.status) == ("refused", "msg_id_reused", "PENDING")
    assert balance(everyday) == before and not refunds().exists()


def test_an_unknown_status_after_a_final_one_is_flagged_and_kept(pay):
    transfer = pay()
    deliver(answer(transfer, "ACSC"))
    result = deliver(answer(transfer, "ZZZZ"))
    assert (result.outcome, result.code) == ("flagged", "unknown_status")
    kept = NetworkMessage.objects.get(direction="IN", tx_status="ZZZZ")
    assert (kept.outcome, kept.detail) == ("FLAGGED", "unknown_status")


def test_messages_with_no_effect_are_kept_for_staff(pay):
    transfer = pay()
    deliver(answer(transfer, "ZZZZ"))
    deliver(answer(transfer, "ACSC"))
    deliver(answer(transfer, "ACSP"))
    kept = dict(NetworkMessage.objects.filter(direction="IN").values_list("tx_status", "outcome"))
    assert kept == {"ZZZZ": "FLAGGED", "ACSC": "APPLIED", "ACSP": "NO_EFFECT"}


def test_a_flagged_message_sent_again_gets_the_same_answer(pay):
    transfer = pay()
    deliver(answer(transfer, "ACSC"))
    xml = answer(transfer, "RJCT", "AC04")
    first, again = deliver(xml), deliver(xml)
    assert (first.code, again.outcome, again.code) == (
        "contradicts_final_status",
        "duplicate",
        "contradicts_final_status",
    )


def test_a_parallel_delivery_that_stored_the_same_id_first_makes_this_one_a_refusal(
    pay, everyday, monkeypatch
):
    """The IntegrityError path: another payment's message took the MsgId between our check and our insert."""
    first, second = pay(), pay()
    original_apply = network._apply
    calls = []

    def apply_after_losing_a_race(xml, report, transfer_id, received_by, now):
        calls.append(transfer_id)
        if len(calls) == 1:  # the other delivery committed its row first; our insert then fails
            NetworkMessage.objects.create(
                direction="IN", kind="pacs.002", msg_id=report.msg_id, body=b"<other/>", sha256="f" * 64,
                transfer=first, outcome="NOTED", created_at=now,
            )  # fmt: skip
            raise IntegrityError("duplicate key value violates unique constraint")
        return original_apply(xml, report, transfer_id, received_by, now)

    monkeypatch.setattr(network, "_apply", apply_after_losing_a_race)
    before = balance(everyday)
    result = deliver(answer(second, "RJCT", "AC04", msg_id="OTHR-RACE"))
    second.refresh_from_db()
    assert (result.outcome, result.code, second.status) == ("refused", "msg_id_reused", "PENDING")
    assert balance(everyday) == before and not refunds().exists()


def test_a_message_for_no_payment_keeps_its_message_id_for_staff(pay):
    transfer = pay()
    deliver(answer(transfer, msg_id="OTHR-LOST", **{str(transfer.uetr): str(uuid.uuid4())}))
    assert NetworkMessage.objects.get(direction="IN").msg_id == "OTHR-LOST"


def test_the_simulator_needs_a_reason_to_reject_and_must_be_switched_on(pay, settings):
    transfer = pay()
    with pytest.raises(CommandError):
        call_command("simulate_other_bank", transfer.reference, "--status", "RJCT")
    settings.NOVABANK = {**settings.NOVABANK, "SIMULATOR": False}
    with pytest.raises(CommandError):
        call_command("simulate_other_bank", transfer.reference, "--status", "ACSC")
    assert not NetworkMessage.objects.filter(direction="IN").exists()
