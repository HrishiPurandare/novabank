"""F4a: the AED 2.00 fee on a payment to another bank. Charged with the payment, outside both limits, and
given back only when a system failure stopped the payment, a decision stored with the rejection."""

import uuid
from datetime import timedelta
from decimal import Decimal
from itertools import count

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from banking.models import Transaction
from payments import network, reasons, rules
from payments.iso20022 import build_pacs002
from payments.models import Beneficiary, Transfer
from payments.services import create_transfer

EXTERNAL_IBAN = "AE070331234567890123456"
URL = "/api/transfers/"
ids = count(1)


@pytest.fixture
def payee(user):
    return Beneficiary.objects.create(
        owner=user, name="Rohit Patil", iban=EXTERNAL_IBAN, status="ACTIVE",
        activated_at=timezone.now() - timedelta(days=2),
    )  # fmt: skip


@pytest.fixture
def everyday(make_account, user):
    return make_account(user, balance="80000.00", nickname="Everyday")


def send(api, key=None, **body):
    return api.post(URL, body, format="json", HTTP_IDEMPOTENCY_KEY=key or str(uuid.uuid4()))


def pay(user, account, payee, amount="100.00", key=None) -> Transfer:
    data = {"from_account": account.id, "beneficiary": payee.id, "amount": Decimal(amount)}
    transfer, _ = create_transfer(user, data, idempotency_key=key or str(uuid.uuid4()), now=timezone.now())
    return transfer


def reject(transfer, reason):
    xml = build_pacs002(
        transfer, msg_id=f"OTHR-{next(ids)}", created_at=timezone.now(), status="RJCT", reason=reason
    )
    return network.receive_pacs002(xml, received_by="test", now=timezone.now())


def balance(account) -> Decimal:
    account.refresh_from_db()
    return account.balance


# ---------- charged with the payment ----------


def test_just_enough_pays_amount_and_fee_as_two_lines(auth_api, make_account, user, payee):
    account = make_account(user, balance="102.00")
    response = send(auth_api, from_account=account.id, beneficiary=payee.id, amount="100.00")
    assert response.status_code == 201 and response.json()["fee"] == "2.00"
    assert balance(account) == Decimal("0.00")
    # Newest first: the fee on top, the amount below, and each line's running balance right.
    lines = auth_api.get(f"/api/accounts/{account.id}/transactions/").json()["results"]
    reference = response.json()["reference"]
    assert [(t["category"], t["amount"], t["balance_after"], t["reference"]) for t in lines] == [
        ("FEE", "2.00", "0.00", f"{reference}F"),
        ("TRANSFER_OUT", "100.00", "2.00", f"{reference}D"),
    ]
    assert lines[0]["description"] == f"Transfer fee {reference}"


def test_one_fils_short_moves_nothing(auth_api, make_account, user, payee):
    account = make_account(user, balance="101.99")
    response = send(auth_api, from_account=account.id, beneficiary=payee.id, amount="100.00")
    assert response.status_code == 400 and response.json()["code"] == "insufficient_funds"
    assert response.json()["detail"] == "You need AED 102.00 for this payment, including the AED 2.00 fee."
    assert balance(account) == Decimal("101.99")
    assert not Transaction.objects.exists() and not Transfer.objects.exists()


def test_own_account_and_novabank_payments_are_free(auth_api, make_account, make_user, user):
    current = make_account(user, balance="100.00")
    savings = make_account(user, balance="0.00", type="SAVINGS")
    aniket_account = make_account(make_user(email="aniket@example.com", full_name="Aniket Kulkarni"))
    novabank_payee = Beneficiary.objects.create(
        owner=user, name="Aniket Kulkarni", iban=aniket_account.iban, status="ACTIVE",
        activated_at=timezone.now() - timedelta(days=2),
    )  # fmt: skip
    own = send(auth_api, from_account=current.id, to_account=savings.id, amount="50.00").json()
    internal = send(auth_api, from_account=current.id, beneficiary=novabank_payee.id, amount="50.00").json()
    assert (own["kind"], own["fee"]) == ("OWN", "0.00")
    assert (internal["kind"], internal["fee"]) == ("INTERNAL", "0.00")
    assert balance(current) == Decimal("0.00")
    assert not Transaction.objects.filter(category="FEE").exists()


def test_the_fee_is_outside_the_daily_limit(auth_api, make_account, user, payee):
    account = make_account(user, balance="50002.00")
    response = send(auth_api, from_account=account.id, beneficiary=payee.id, amount="50000.00")
    assert response.status_code == 201
    assert balance(account) == Decimal("0.00")
    assert rules.sent_today(user, timezone.now()) == Decimal("50000.00")


def test_the_fee_is_outside_the_new_payee_limit(auth_api, make_account, user):
    new = Beneficiary.objects.create(
        owner=user, name="New Payee", iban=EXTERNAL_IBAN, status="ACTIVE",
        activated_at=timezone.now() - timedelta(hours=1),
    )  # fmt: skip
    account = make_account(user, balance="10002.00")
    assert send(auth_api, from_account=account.id, beneficiary=new.id, amount="10000.00").status_code == 201


def test_a_repeated_request_charges_the_fee_once(auth_api, everyday, payee):
    body = {"from_account": everyday.id, "beneficiary": payee.id, "amount": "100.00"}
    first = send(auth_api, key="same", **body)
    again = send(auth_api, key="same", **body)
    assert again.headers["Idempotent-Replayed"] == "true" and again.json()["id"] == first.json()["id"]
    assert Transaction.objects.filter(category="FEE").count() == 1
    assert balance(everyday) == Decimal("79898.00")


def test_the_pacs008_amount_is_the_payment_alone(auth_api, everyday, payee):
    transfer = send(auth_api, from_account=everyday.id, beneficiary=payee.id, amount="100.00").json()
    xml = auth_api.get(f"{URL}{transfer['id']}/pacs008/").content
    assert b'<IntrBkSttlmAmt Ccy="AED">100.00</IntrBkSttlmAmt>' in xml and b"<ChrgBr>SLEV</ChrgBr>" in xml


# ---------- given back only for a system failure ----------


def test_a_system_failure_gives_back_amount_and_fee(auth_api, user, everyday, payee):
    transfer = pay(user, everyday, payee)
    assert reject(transfer, "AB08").outcome == "applied"
    assert balance(everyday) == Decimal("80000.00")
    lines = auth_api.get(f"/api/accounts/{everyday.id}/transactions/?category=REFUND").json()["results"]
    assert [(t["amount"], t["reference"], t["balance_after"]) for t in lines] == [
        ("2.00", f"{transfer.reference}FR", "80000.00"),  # amount first, then fee: the fee is on top
        ("100.00", f"{transfer.reference}R", "79998.00"),
    ]
    shown = auth_api.get(f"{URL}{transfer.id}/").json()
    assert (shown["rejection"], shown["fee"], shown["fee_refunded"]) == ("technical_problem", "2.00", True)


def test_a_wrong_account_gives_back_the_amount_only(auth_api, user, everyday, payee):
    transfer = pay(user, everyday, payee)
    reject(transfer, "AC01")
    assert balance(everyday) == Decimal("79998.00")
    assert Transaction.objects.filter(category="REFUND").count() == 1
    assert auth_api.get(f"{URL}{transfer.id}/").json()["fee_refunded"] is False


@pytest.mark.parametrize("code", sorted(reasons.SYSTEM_FAILURE))
def test_every_system_failure_code_gives_the_fee_back(user, everyday, payee, code):
    transfer = pay(user, everyday, payee)
    reject(transfer, code)
    transfer.refresh_from_db()
    assert transfer.fee_refund is not None and balance(everyday) == Decimal("80000.00")


@pytest.mark.parametrize("code", [*sorted(reasons.OTHER), "ZZ99"])
def test_every_other_code_keeps_the_fee(user, everyday, payee, code):
    transfer = pay(user, everyday, payee)
    reject(transfer, code)
    transfer.refresh_from_db()
    assert transfer.status == "REJECTED" and transfer.fee_refund is None
    assert balance(everyday) == Decimal("79998.00")


def test_compliance_unstated_and_unknown_look_the_same_with_the_fee(auth_api, user, everyday, payee):
    answers = []
    for code in ["RR04", "MS03", "ZZ99"]:
        transfer = pay(user, everyday, payee)
        reject(transfer, code)
        shown = auth_api.get(f"{URL}{transfer.id}/").json()
        answers.append((shown["rejection"], shown["fee"], shown["fee_refunded"]))
    assert answers == [("not_accepted", "2.00", False)] * 3


def test_a_second_rejection_on_the_other_side_moves_no_fee(user, everyday, payee):
    transfer = pay(user, everyday, payee)
    reject(transfer, "AC01")
    assert reject(transfer, "AB08").code == "reason_conflict"
    transfer.refresh_from_db()
    assert transfer.fee_refund is None and balance(everyday) == Decimal("79998.00")


def test_a_payment_from_before_the_fee_gets_no_fee_back(auth_api, user, everyday, payee):
    transfer = pay(user, everyday, payee)
    fee_line = transfer.fee_debit
    # As 1.2.3 left it: no fee charged, so the database default 0.00 and no fee line.
    Transfer.objects.filter(pk=transfer.pk).update(fee=Decimal("0.00"), fee_debit=None)
    fee_line.delete()
    everyday.refresh_from_db()
    everyday.balance += Decimal("2.00")
    everyday.save()
    reject(Transfer.objects.get(pk=transfer.pk), "AB08")
    assert balance(everyday) == Decimal("80000.00")
    assert not Transaction.objects.filter(reference=f"{transfer.reference}FR").exists()
    assert auth_api.get(f"{URL}{transfer.id}/").json()["fee_refunded"] is None


def test_a_changed_code_table_changes_nothing_for_an_old_rejection(
    auth_api, user, everyday, payee, monkeypatch
):
    transfer = pay(user, everyday, payee)
    reject(transfer, "AB08")
    before = auth_api.get(f"{URL}{transfer.id}/").json()
    monkeypatch.setattr(reasons, "SYSTEM_FAILURE", reasons.SYSTEM_FAILURE - {"AB08"})
    stored = Transfer.objects.get(pk=transfer.pk)
    stored.save()  # still valid: the constraint reads stored values only
    assert auth_api.get(f"{URL}{transfer.id}/").json() == before


def test_a_pending_or_completed_payment_has_no_fee_result(auth_api, user, everyday, payee):
    transfer = pay(user, everyday, payee)
    assert auth_api.get(f"{URL}{transfer.id}/").json()["fee_refunded"] is None


# ---------- the database refuses a wrong fee ----------


def _fee_line(account, reference):
    return Transaction.objects.create(
        account=account, direction="CREDIT", category="REFUND", amount=Decimal("2.00"),
        balance_after=account.balance, description="x", reference=reference,
    )  # fmt: skip


def test_the_database_refuses_a_fee_refund_when_the_fee_was_kept(user, everyday, payee):
    transfer = pay(user, everyday, payee)
    reject(transfer, "AC01")
    transfer.refresh_from_db()
    transfer.fee_refund = _fee_line(everyday, f"{transfer.reference}FR")
    with pytest.raises(IntegrityError), transaction.atomic():
        transfer.save()


def test_the_database_refuses_a_system_failure_without_its_fee_refund(user, everyday, payee):
    transfer = pay(user, everyday, payee)
    reject(transfer, "AB08")
    with pytest.raises(IntegrityError), transaction.atomic():
        Transfer.objects.filter(pk=transfer.pk).update(fee_refund=None)


def test_the_database_refuses_a_fee_without_its_line(user, everyday, payee):
    transfer = pay(user, everyday, payee)
    with pytest.raises(IntegrityError), transaction.atomic():
        Transfer.objects.filter(pk=transfer.pk).update(fee_debit=None)


def test_the_database_refuses_a_fee_line_that_is_the_payment_debit(user, everyday, payee):
    transfer = pay(user, everyday, payee)
    with pytest.raises(IntegrityError), transaction.atomic():
        Transfer.objects.filter(pk=transfer.pk).update(fee_debit=transfer.debit)


def test_a_beneficiary_says_what_paying_it_costs(auth_api, user, payee, make_account, make_user):
    aniket_account = make_account(make_user(email="aniket@example.com", full_name="Aniket Kulkarni"))
    Beneficiary.objects.create(
        owner=user, name="Aniket Kulkarni", iban=aniket_account.iban, status="ACTIVE",
        activated_at=timezone.now() - timedelta(days=2),
    )  # fmt: skip
    fees = {b["name"]: b["transfer_fee"] for b in auth_api.get("/api/beneficiaries/").json()["results"]}
    assert fees == {"Rohit Patil": "2.00", "Aniket Kulkarni": "0.00"}


@pytest.mark.django_db(transaction=True)
def test_payments_from_before_the_fee_migrate_as_free(django_user_model):
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    before = [("payments", "0006_operator_may_deliver_pacs002")]
    executor = MigrationExecutor(connection)
    executor.migrate(before)
    old = executor.loader.project_state(before).apps
    owner = old.get_model("users", "User").objects.create(email="old@example.com", full_name="Old Customer")
    account = old.get_model("banking", "Account").objects.create(
        owner=owner, iban="AE490339999000000000001", type="CURRENT", opened_at=timezone.now()
    )
    debit = old.get_model("banking", "Transaction").objects.create(
        account=account, direction="DEBIT", category="TRANSFER_OUT", amount=1, balance_after=0,
        description="x", reference="OLD1D", created_at=timezone.now(),
    )  # fmt: skip
    pk = old.get_model("payments", "Transfer").objects.create(
        owner=owner, reference="OLD1", kind="LOCAL", status="PENDING", from_account=account,
        creditor_name="X", creditor_iban=EXTERNAL_IBAN, amount=1, idempotency_key="k1",
        request_fingerprint="x", debit=debit, created_at=timezone.now(),
    ).pk  # fmt: skip
    executor = MigrationExecutor(connection)
    executor.migrate(executor.loader.graph.leaf_nodes())
    migrated = Transfer.objects.get(pk=pk)
    assert (migrated.fee, migrated.fee_debit, migrated.fee_refund) == (Decimal("0.00"), None, None)
