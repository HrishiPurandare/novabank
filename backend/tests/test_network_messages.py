"""F2a: the bank keeps the exact pacs.008 it sent, each payment keeps its settlement date, and the
database itself refuses a rejected payment without its refund."""

import hashlib
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from django.core.management import call_command
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from banking.models import Account, Transaction
from payments.iso20022 import build_pacs008, settlement_date
from payments.models import Beneficiary, NetworkMessage, Transfer

URL = "/api/transfers/"
EXTERNAL_IBAN = "AE070331234567890123456"


@pytest.fixture
def current(make_account, user):
    return make_account(user, balance="80000.00")


@pytest.fixture
def payee(user):
    def make(iban=EXTERNAL_IBAN, name="Rohit Patil"):
        return Beneficiary.objects.create(
            owner=user, name=name, iban=iban, status="ACTIVE", activated_at=timezone.now() - timedelta(days=2)
        )

    return make


def send(api, account, beneficiary, amount="250.00"):
    body = {"from_account": account.id, "beneficiary": beneficiary.id, "amount": amount}
    response = api.post(URL, body, format="json", HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()))
    assert response.status_code == 201, response.content
    return Transfer.objects.get(pk=response.json()["id"])


# ---------- the sent copy ----------


def test_a_payment_to_another_bank_keeps_the_exact_message_it_sent(auth_api, current, payee):
    transfer = send(auth_api, current, payee())
    message = NetworkMessage.objects.get()
    assert (message.direction, message.kind, message.outcome) == ("OUT", "pacs.008", "SENT")
    assert message.transfer == transfer and message.msg_id == f"MSG-{transfer.reference}"
    assert bytes(message.body) == build_pacs008(transfer)  # the same bytes the golden-file builder gives
    assert message.sha256 == hashlib.sha256(bytes(message.body)).hexdigest()


def test_a_payment_to_another_bank_keeps_its_settlement_date(auth_api, current, payee):
    transfer = send(auth_api, current, payee())
    assert transfer.settlement_date == settlement_date(transfer.created_at)
    assert transfer.status_changed_at == transfer.created_at


def test_payments_inside_novabank_send_no_message(auth_api, current, payee, user, make_user, make_account):
    savings = make_account(user, type="SAVINGS")
    aniket = make_account(make_user(email="aniket@example.com"))
    send(auth_api, current, payee(iban=aniket.iban, name="Aniket Kulkarni"))
    body = {"from_account": current.id, "to_account": savings.id, "amount": "1.00"}
    auth_api.post(URL, body, format="json", HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()))
    assert Transfer.objects.count() == 2
    assert not NetworkMessage.objects.exists()
    assert not Transfer.objects.filter(settlement_date__isnull=False).exists()


def test_the_message_shown_is_the_one_sent_even_after_names_change(auth_api, current, payee, user):
    transfer = send(auth_api, current, payee())
    sent = bytes(NetworkMessage.objects.get().body)
    type(user).objects.filter(pk=user.pk).update(full_name="Priya Deshpande Kale")  # edited in the admin
    Transfer.objects.filter(pk=transfer.pk).update(creditor_name="Rohit P.")

    response = auth_api.get(f"{URL}{transfer.id}/pacs008/")
    assert response.content == sent
    assert build_pacs008(Transfer.objects.get()) != sent  # building it again would no longer match


# ---------- what the database refuses ----------


@pytest.fixture
def pending(auth_api, current, payee):
    return send(auth_api, current, payee())


def refund_line(transfer):
    account = transfer.from_account
    return Transaction.objects.create(
        account=account,
        direction="CREDIT",
        category="REFUND",
        amount=transfer.amount,
        balance_after=account.balance + transfer.amount,
        description="Refund",
        reference=f"{transfer.reference}R",
        created_at=timezone.now(),
    )


@pytest.mark.parametrize(
    "change",
    [
        {"status": "REJECTED", "rejection_cause": "OTHER"},  # no refund
        {"status": "REJECTED", "refund": True},  # no cause
        {"status": "COMPLETED", "rejection_cause": "OTHER", "refund": True},  # refunded but not rejected
        {"status": "PENDING", "rejection_cause": "SYSTEM"},  # a cause without a rejection
    ],
    ids=["rejected-without-refund", "rejected-without-cause", "refund-without-rejection", "cause-only"],
)
def test_a_rejection_is_saved_only_with_its_refund_and_cause(pending, change):
    if change.pop("refund", False):
        change["refund"] = refund_line(pending)
    with pytest.raises(IntegrityError), transaction.atomic():
        Transfer.objects.filter(pk=pending.pk).update(**change)


def test_a_rejection_with_its_refund_and_cause_is_saved(pending):
    Transfer.objects.filter(pk=pending.pk).update(
        status="REJECTED", rejection_cause="OTHER", reason_code="AC04", refund=refund_line(pending)
    )
    assert Transfer.objects.get().status == "REJECTED"


def test_a_payment_can_have_only_one_refund_line(pending):
    refund_line(pending)
    with pytest.raises(IntegrityError), transaction.atomic():
        refund_line(pending)  # same TRF…R reference


def message(transfer, msg_id="OTHR-1", outcome="APPLIED"):
    return NetworkMessage.objects.create(
        direction="IN", kind="pacs.002", msg_id=msg_id, body=b"<x/>", sha256="0" * 64,
        transfer=transfer, outcome=outcome,
    )  # fmt: skip


def test_the_same_incoming_message_id_is_stored_once(pending):
    message(pending)
    with pytest.raises(IntegrityError), transaction.atomic():
        message(pending, outcome="NOTED")


def test_refused_messages_never_block_a_corrected_one(pending):
    message(pending, outcome="REFUSED")
    message(pending, outcome="REFUSED")
    message(pending)
    assert NetworkMessage.objects.filter(direction="IN").count() == 3


# ---------- demo data ----------


def test_seed_reset_works_after_a_demo_customer_paid_another_bank(db, settings):
    from payments.services import create_transfer

    settings.DEBUG = True
    call_command("seed", "--today", "2026-11-22")
    priya = Account.objects.get(owner__email="priya@example.com", type="CURRENT")
    payee = Beneficiary.objects.create(
        owner=priya.owner, name="Rohit Patil", iban=EXTERNAL_IBAN, status="ACTIVE",
        activated_at=timezone.now() - timedelta(days=2),
    )  # fmt: skip
    create_transfer(
        priya.owner,
        {"from_account": priya.id, "beneficiary": payee.id, "amount": Decimal("100.00")},
        idempotency_key="before-reset",
        now=timezone.now(),
    )
    assert NetworkMessage.objects.count() == 1
    call_command("seed", "--reset", "--today", "2026-11-22")
    assert not NetworkMessage.objects.exists() and not Transfer.objects.exists()


# ---------- the migration fills the settlement date of payments made before it ----------

BEFORE = [
    ("payments", "0003_names_and_remarks_on_one_line"),
    ("banking", "0002_statement_text_fits_longest_names"),
]
AFTER = [("payments", "0005_settlement_date_of_earlier_payments"), ("banking", "0003_refund_category")]
DUBAI = ZoneInfo("Asia/Dubai")


@pytest.mark.django_db(transaction=True)
def test_the_migration_gives_earlier_payments_their_settlement_date(django_user_model):
    executor = MigrationExecutor(connection)
    executor.migrate(BEFORE)
    old = executor.loader.project_state(BEFORE).apps
    owner = old.get_model("users", "User").objects.create(email="old@example.com", full_name="Old Customer")
    account = old.get_model("banking", "Account").objects.create(
        owner=owner, iban="AE490339999000000000001", type="CURRENT", opened_at=timezone.now()
    )
    friday_afternoon = datetime(2026, 11, 27, 15, 0, tzinfo=DUBAI)  # after the cut-off, before a weekend
    made = {}
    for n, kind in enumerate(["LOCAL", "OWN"]):
        debit = old.get_model("banking", "Transaction").objects.create(
            account=account, direction="DEBIT", category="TRANSFER_OUT", amount=1, balance_after=0,
            description="x", reference=f"OLD{n}D", created_at=friday_afternoon,
        )  # fmt: skip
        made[kind] = old.get_model("payments", "Transfer").objects.create(
            owner=owner, reference=f"OLD{n}", kind=kind, status="PENDING", from_account=account,
            creditor_name="X", creditor_iban=EXTERNAL_IBAN, amount=1, idempotency_key=f"k{n}",
            request_fingerprint="x", debit=debit, created_at=friday_afternoon,
        ).pk  # fmt: skip

    executor = MigrationExecutor(connection)  # reload: the graph state changed
    executor.migrate(AFTER)
    then = executor.loader.project_state(AFTER).apps.get_model("payments", "Transfer")  # columns of 0005
    local, own = then.objects.get(pk=made["LOCAL"]), then.objects.get(pk=made["OWN"])
    assert local.settlement_date == datetime(2026, 11, 30).date()  # Monday
    assert own.settlement_date is None
    assert local.status_changed_at == local.created_at == own.status_changed_at
    assert (local.reason_code, local.rejection_cause, local.refund) == ("", "", None)
    executor = MigrationExecutor(connection)
    executor.migrate(executor.loader.graph.leaf_nodes())


def test_the_message_carries_the_stored_settlement_date(pending):
    pending.settlement_date = settlement_date(pending.created_at) + timedelta(days=1)  # e.g. a new holiday
    xml = build_pacs008(pending)
    assert f"<IntrBkSttlmDt>{pending.settlement_date.isoformat()}</IntrBkSttlmDt>".encode() in xml


@pytest.mark.parametrize(
    "change",
    [
        {"status": "REJECTED "},  # not a known status, so the rejection rule never applied
        {"status": "REJECTED", "rejection_cause": "WHATEVER", "refund": True},  # not a known cause
        {"status": "REJECTED", "rejection_cause": "OTHER", "refund": "debit"},  # the payment's own debit
        {
            "kind": "INTERNAL",
            "status": "REJECTED",
            "rejection_cause": "OTHER",
            "refund": True,
        },  # never sent out
    ],
    ids=["unknown-status", "unknown-cause", "debit-as-refund", "internal-rejected"],
)
def test_a_rejection_needs_a_real_refund_of_a_payment_to_another_bank(pending, change):
    if refund := change.pop("refund", None):
        change["refund"] = pending.debit if refund == "debit" else refund_line(pending)
    with pytest.raises(IntegrityError), transaction.atomic():
        Transfer.objects.filter(pk=pending.pk).update(**change)
