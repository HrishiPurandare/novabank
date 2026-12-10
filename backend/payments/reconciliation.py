"""The daily check that money and messages agree (F3, BR-305). Read-only: it reports, never repairs.

A Dubai day covers every payment to another bank made **or** finalised that day, and every refund line of
that day. Each payment becomes plain `Facts`, and `check` compares them with the rules, so the faults the
database already refuses (a fee refund after AC01, none after AB08) can still be shown to be caught.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.db.models import Q

from banking.models import Transaction
from payments.models import NetworkMessage, Transfer
from payments.network import COMPLETED_CODES, REJECTED_CODE
from payments.rules import DUBAI


@dataclass(frozen=True)
class Facts:
    reference: str
    status: str
    cause: str
    amount: Decimal
    fee: Decimal  # as stored with the payment, never today's setting
    debit: Decimal | None
    fee_line: Decimal | None
    refund: Decimal | None
    fee_refund: Decimal | None
    answered: bool  # an applied pacs.002 that matches the final status
    message_needed: bool  # made after NovaBank started keeping the pacs.008 it sends
    message_stored: bool


@dataclass
class Report:
    payments: int = 0
    paid: Decimal = Decimal("0.00")
    refund_lines: int = 0
    refunded: Decimal = Decimal("0.00")
    differences: list[str] = field(default_factory=list)


def aed(amount: Decimal) -> str:
    return f"AED {amount:,.2f}"


def check(f: Facts) -> list[str]:
    problems = []
    if f.debit != f.amount:
        problems.append(f"debit {aed(f.debit or 0)}, not {aed(f.amount)}")
    if (f.fee_line or Decimal(0)) != f.fee:
        problems.append(f"fee line {aed(f.fee_line or 0)}, not {aed(f.fee)}")
    if f.status == "REJECTED":
        if f.refund is None:
            problems.append("REJECTED without a refund")
        elif f.refund != f.amount:
            problems.append(f"refund {aed(f.refund)}, not {aed(f.amount)}")
        fee_due = f.cause == "SYSTEM" and f.fee > 0
        if fee_due and f.fee_refund is None:
            problems.append("no fee refund after a system failure")
        elif fee_due and f.fee_refund != f.fee:
            problems.append(f"fee refund {aed(f.fee_refund)}, not {aed(f.fee)}")
        elif not fee_due and f.fee_refund is not None:
            problems.append(f"fee refund {aed(f.fee_refund)} without a system failure")
    elif f.refund is not None or f.fee_refund is not None:
        problems.append(f"refund on a {f.status} payment")
    if f.status != "PENDING" and not f.answered:
        problems.append(f"{f.status} without its applied pacs.002")
    if f.message_needed and not f.message_stored:
        problems.append("no stored pacs.008")
    return [f"{f.reference}: {p}" for p in problems]


def reconcile(day: date) -> Report:
    start = datetime.combine(day, time.min, tzinfo=DUBAI)
    end = start + timedelta(days=1)
    report = Report()
    first_stored = (
        NetworkMessage.objects.filter(direction="OUT", kind=NetworkMessage.Kind.PACS008)
        .order_by("created_at")
        .values_list("created_at", flat=True)
        .first()
    )
    transfers = (
        Transfer.objects.filter(kind=Transfer.Kind.LOCAL)
        .filter(
            Q(created_at__gte=start, created_at__lt=end)
            | Q(status_changed_at__gte=start, status_changed_at__lt=end, status__in=["COMPLETED", "REJECTED"])
        )
        .select_related("debit", "fee_debit", "refund", "fee_refund")
        .prefetch_related("network_messages")
        .order_by("created_at", "id")
    )
    for t in transfers:
        report.payments += 1
        report.paid += t.amount
        messages = list(t.network_messages.all())
        wanted = COMPLETED_CODES if t.status == Transfer.Status.COMPLETED else {REJECTED_CODE}
        facts = Facts(
            reference=t.reference,
            status=t.status,
            cause=t.rejection_cause,
            amount=t.amount,
            fee=t.fee,
            debit=t.debit.amount,
            fee_line=t.fee_debit.amount if t.fee_debit else None,
            refund=t.refund.amount if t.refund else None,
            fee_refund=t.fee_refund.amount if t.fee_refund else None,
            answered=any(
                m.direction == "IN" and m.outcome == NetworkMessage.Outcome.APPLIED and m.tx_status in wanted
                for m in messages
            ),
            message_needed=first_stored is not None and t.created_at >= first_stored,
            message_stored=any(
                m.direction == "OUT" and m.kind == NetworkMessage.Kind.PACS008 for m in messages
            ),
        )
        report.differences += check(facts)

    # Every refund line of the day must be the refund (or fee refund) of a rejected payment.
    for line in Transaction.objects.filter(
        category=Transaction.Category.REFUND, created_at__gte=start, created_at__lt=end
    ):
        report.refund_lines += 1
        report.refunded += line.amount
        owner = Transfer.objects.filter(Q(refund=line) | Q(fee_refund=line), status=Transfer.Status.REJECTED)
        if not owner.exists():
            report.differences.append(f"{line.reference}: refund line without a rejected payment")
    # And every fee line of the day must be a payment's fee.
    fee_lines = Transaction.objects.filter(
        category=Transaction.Category.FEE, created_at__gte=start, created_at__lt=end
    )
    for line in fee_lines:
        if not Transfer.objects.filter(fee_debit=line).exists():
            report.differences.append(f"{line.reference}: fee line without its payment")
    return report
