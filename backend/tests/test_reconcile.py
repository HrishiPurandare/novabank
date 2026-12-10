"""F3: the daily check that money and messages agree (BR-305). Read-only; exit code 1 on any difference."""

from datetime import date, datetime, time
from decimal import Decimal
from io import StringIO

import pytest
from django.core.management import call_command

from banking.models import Transaction
from payments import reconciliation
from payments.iso20022 import build_pacs002
from payments.models import Beneficiary, Transfer
from payments.rules import DUBAI
from payments.services import create_transfer
from tests.test_fees import ids, network

DAY = date(2026, 12, 10)  # Thu


def at(day: date, hour: int) -> datetime:
    return datetime.combine(day, time(hour), tzinfo=DUBAI)


@pytest.fixture
def account(make_account, user):
    return make_account(user, balance="10000.00", nickname="Everyday")


@pytest.fixture
def payee(user):
    return Beneficiary.objects.create(
        owner=user, name="Fatima Noor", iban="AE070331234567890123456", status="ACTIVE",
        activated_at=at(date(2026, 11, 1), 9),
    )  # fmt: skip


@pytest.fixture
def make(user, account, payee):
    def make(day=DAY, amount="100.00", answer=None, reason=None, answered_on=None) -> Transfer:
        data = {"from_account": account.id, "beneficiary": payee.id, "amount": Decimal(amount)}
        transfer, _ = create_transfer(user, data, idempotency_key=f"k{next(ids)}", now=at(day, 9))
        if answer:
            when = at(answered_on or day, 11)
            xml = build_pacs002(
                transfer, msg_id=f"OTHR-{next(ids)}", created_at=when, status=answer, reason=reason
            )
            assert network.receive_pacs002(xml, received_by="test", now=when).outcome == "applied"
            transfer.refresh_from_db()
        return transfer

    return make


def run(day=DAY) -> tuple[int, str]:
    out = StringIO()
    try:
        call_command("reconcile", "--date", day.isoformat(), stdout=out)
        code = 0
    except SystemExit as exit_:
        code = exit_.code
    return code, out.getvalue()


def test_a_clean_day_with_one_ab08_and_one_ac01_has_no_differences(make):
    make()  # still pending
    make(answer="ACSC")
    make(answer="RJCT", reason="AB08")
    make(answer="RJCT", reason="AC01")
    code, out = run()
    assert code == 0, out
    assert "4 payments to other banks" in out and "No differences." in out
    assert "refund lines: 3, AED 202.00" in out  # 100 + 2 (AB08) and 100 (AC01)


def test_another_day_is_not_checked(make):
    make(day=date(2026, 12, 9))
    code, out = run()
    assert code == 0 and "0 payments to other banks" in out


def test_a_refund_of_another_amount_is_named(make):
    transfer = make(answer="RJCT", reason="AC01")
    Transaction.objects.filter(pk=transfer.refund_id).update(amount=Decimal("90.00"))
    code, out = run()
    assert code == 1 and f"{transfer.reference}: refund AED 90.00, not AED 100.00" in out


def test_a_payment_made_monday_and_rejected_thursday_is_checked_on_thursday(make):
    transfer = make(day=date(2026, 12, 7), answer="RJCT", reason="AC01", answered_on=DAY)
    Transaction.objects.filter(pk=transfer.refund_id).update(amount=Decimal("1.00"))
    code, out = run(DAY)
    assert code == 1 and transfer.reference in out


def test_a_refund_line_without_a_rejected_payment_is_named(make, account):
    transfer = make()
    Transaction.objects.create(
        account=account, direction="CREDIT", category="REFUND", amount=Decimal("100.00"),
        balance_after=account.balance, description="x", counterparty="x",
        reference=f"{transfer.reference}R", created_at=at(DAY, 12),
    )  # fmt: skip
    code, out = run()
    assert code == 1 and f"{transfer.reference}R: refund line without a rejected payment" in out


def test_a_fee_line_without_its_payment_is_named(make, account):
    transfer = make()
    Transaction.objects.create(
        account=account, direction="DEBIT", category="FEE", amount=Decimal("2.00"),
        balance_after=account.balance, description="x", counterparty="NovaBank",
        reference=f"{transfer.reference}X", created_at=at(DAY, 12),
    )  # fmt: skip
    code, out = run()
    assert code == 1 and f"{transfer.reference}X: fee line without its payment" in out


def test_a_final_status_without_its_answer_is_named(make):
    transfer = make()
    Transfer.objects.filter(pk=transfer.pk).update(status="COMPLETED", status_changed_at=at(DAY, 12))
    code, out = run()
    assert code == 1 and f"{transfer.reference}: COMPLETED without its applied pacs.002" in out


def test_a_payment_without_its_sent_message_is_named(make):
    make()
    transfer = make()
    transfer.network_messages.filter(direction="OUT").delete()
    code, out = run()
    assert code == 1 and f"{transfer.reference}: no stored pacs.008" in out


def test_payments_from_before_messages_were_stored_are_not_named(make):
    transfer = make()
    transfer.network_messages.all().delete()  # the only payment, as if made before F2
    assert run()[0] == 0


def test_a_fee_line_that_differs_from_the_stored_fee_is_named(make, settings):
    transfer = make()
    Transaction.objects.filter(pk=transfer.fee_debit_id).update(amount=Decimal("3.00"))
    settings.NOVABANK = {**settings.NOVABANK, "LOCAL_TRANSFER_FEE": "3.00"}  # today's setting is no excuse
    code, out = run()
    assert code == 1 and f"{transfer.reference}: fee line AED 3.00, not AED 2.00" in out


# The database refuses the next faults (F4 constraints), so the checking function is proven on its own.


def facts(**overrides) -> reconciliation.Facts:
    base = dict(
        reference="TRF1", status="REJECTED", cause="OTHER", amount=Decimal("100.00"), fee=Decimal("2.00"),
        debit=Decimal("100.00"), fee_line=Decimal("2.00"), refund=Decimal("100.00"), fee_refund=None,
        answered=True, message_needed=True, message_stored=True,
    )  # fmt: skip
    return reconciliation.Facts(**{**base, **overrides})


def test_the_check_passes_good_facts():
    assert reconciliation.check(facts()) == []
    assert reconciliation.check(facts(cause="SYSTEM", fee_refund=Decimal("2.00"))) == []


@pytest.mark.parametrize(
    "overrides, problem",
    [
        ({"fee_refund": Decimal("2.00")}, "fee refund AED 2.00 without a system failure"),
        ({"cause": "SYSTEM"}, "no fee refund after a system failure"),
        ({"cause": "SYSTEM", "fee_refund": Decimal("1.00")}, "fee refund AED 1.00, not AED 2.00"),
        ({"refund": None}, "REJECTED without a refund"),
        ({"debit": Decimal("99.00")}, "debit AED 99.00, not AED 100.00"),
        ({"status": "PENDING", "refund": Decimal("100.00")}, "refund on a PENDING payment"),
    ],
)
def test_the_check_names_each_fault(overrides, problem):
    assert reconciliation.check(facts(**overrides)) == [f"TRF1: {problem}"]


def test_the_day_is_the_dubai_day(user, account, payee):
    """00:30 Dubai is 20:30 UTC the day before: it belongs to the Dubai day, not the UTC one."""
    from datetime import timedelta

    data = {"from_account": account.id, "beneficiary": payee.id, "amount": Decimal("1.00")}
    early = at(DAY, 0) + timedelta(minutes=30)
    late = at(DAY, 23) + timedelta(minutes=59, seconds=59)
    for i, now in enumerate([early, late]):
        create_transfer(user, data, idempotency_key=f"edge{i}", now=now)
    assert "2 payments" in run(DAY)[1]
    assert "0 payments" in run(date(2026, 12, 9))[1]
    assert "0 payments" in run(date(2026, 12, 11))[1]


def test_without_a_date_it_checks_yesterday_in_dubai(make, monkeypatch):
    from django.utils import timezone

    make()  # 09:00 on DAY
    monkeypatch.setattr(timezone, "now", lambda: at(date(2026, 12, 11), 1))  # 21:00 UTC on the 10th
    out = StringIO()
    call_command("reconcile", stdout=out)
    assert "Reconciliation for 2026-12-10" in out.getvalue() and "1 payments" in out.getvalue()
