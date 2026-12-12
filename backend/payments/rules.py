"""Transfer limits from NovaBank's published policy (the text the NovaAsk chatbot answers from):

- "The default daily limit ... is AED 50,000 per customer, across all accounts." Each customer can change
  their own, from AED 0 to 250,000 (F5).
- "Transfers to a newly added beneficiary are limited to AED 10,000 during the first 24 hours after the
  beneficiary is confirmed with the OTP." Counted per IBAN, so re-adding a payee resets nothing.
- A payment the other bank rejected counts towards neither: the money came back (approved 2026-12-03, Q1).
- "Customers can add up to 100 beneficiaries."

Pure functions over a `now` argument, so every boundary can be tested without waiting or mocking the clock.
"""

from datetime import datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db.models import Sum

from banking.iban import NOVABANK_BANK_CODE

DUBAI = ZoneInfo("Asia/Dubai")


def daily_limit(user, now: datetime) -> Decimal:
    """The customer's limit at `now`: their newest confirmed change that has started, else the default.

    A raise starts 12 h after its code; a lowering at once. Nothing runs when a raise starts: it is
    simply the newest row whose `effective_at` has passed (F5, BR-503 and BR-504).
    """
    from payments.models import LimitChange

    in_force = (
        LimitChange.objects.filter(owner=user, state=LimitChange.State.CONFIRMED, effective_at__lte=now)
        .order_by("-effective_at", "-id")
        .first()
    )
    return in_force.amount if in_force else Decimal(settings.NOVABANK["DAILY_LIMIT"])


def scheduled_raise(user, now: datetime):
    """A confirmed raise that hasn't started yet, or None. There is at most one (BR-505)."""
    from payments.models import LimitChange

    return LimitChange.objects.filter(
        owner=user, kind=LimitChange.Kind.RAISE, state=LimitChange.State.CONFIRMED, effective_at__gt=now
    ).first()


def new_beneficiary_limit() -> Decimal:
    return Decimal(settings.NOVABANK["NEW_BENEFICIARY_LIMIT"])


def transfer_fee(iban: str) -> Decimal:
    """AED 2.00 to another UAE bank; nothing to any NovaBank account (bank code 999)."""
    if iban[4:7] == NOVABANK_BANK_CODE:
        return Decimal("0.00")
    return Decimal(settings.NOVABANK["LOCAL_TRANSFER_FEE"])


def is_late(transfer, now: datetime) -> bool:
    """Still on its way at 00:00 Dubai after its settlement date (BR-301, approved Q4). A label only:
    a late payment keeps counting towards the limits and is never refunded or resent by time (BR-302)."""
    return (
        transfer.kind == "LOCAL"
        and transfer.status == "PENDING"
        and transfer.settlement_date is not None
        and now.astimezone(DUBAI).date() > transfer.settlement_date
    )


def start_of_day(now: datetime) -> datetime:
    """Midnight in Dubai: a customer's "day" is their local day, not UTC's."""
    local = now.astimezone(DUBAI)
    return datetime.combine(local.date(), time.min, tzinfo=DUBAI)


def sent_today(user, now: datetime) -> Decimal:
    """Total sent to other people today. Moving money between your own accounts doesn't count."""
    from payments.models import Transfer

    total = (
        # No upper bound on purpose: `now` is read before the customer lock is taken, so a transfer that
        # won the race for the lock can be stamped a moment AFTER this `now`. It still counts.
        # (Found by test_two_accounts_cannot_both_slip_under_the_daily_limit on Postgres.)
        Transfer.objects.filter(owner=user, created_at__gte=start_of_day(now))
        .exclude(kind=Transfer.Kind.OWN)
        .exclude(status=Transfer.Status.REJECTED)  # its money came back, so the allowance does too
        .aggregate(total=Sum("amount"))["total"]
    )
    return total or Decimal("0")


def in_cooling_off(beneficiary, now: datetime) -> bool:
    hours = settings.NOVABANK["NEW_BENEFICIARY_HOURS"]
    return beneficiary.activated_at is not None and now < beneficiary.activated_at + timedelta(hours=hours)


def sent_to_iban_in_last_24_hours(user, iban: str, now: datetime) -> Decimal:
    """What the customer sent to this IBAN in the last 24 hours, through any payee record.

    Counted by IBAN, not by payee, so deleting a payee and adding it again starts nothing afresh.
    No upper bound, for the same reason as `sent_today`.
    """
    from payments.models import Transfer

    hours = settings.NOVABANK["NEW_BENEFICIARY_HOURS"]
    total = (
        Transfer.objects.filter(owner=user, creditor_iban=iban, created_at__gte=now - timedelta(hours=hours))
        .exclude(kind=Transfer.Kind.OWN)
        .exclude(status=Transfer.Status.REJECTED)
        .aggregate(total=Sum("amount"))["total"]
    )
    return total or Decimal("0")
