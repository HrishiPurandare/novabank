"""Changing the customer's daily limit (F5a). One path for both directions: ask, emailed code, confirm.

- Raise: starts exactly 12 h after the code is confirmed (BR-503). A newly confirmed raise replaces one
  that hasn't started (BR-505). It can be cancelled without a code: the limit in force doesn't change.
- Lower: applies the moment its code is confirmed, and cancels a raise that hasn't started (BR-504).
- At confirmation the direction is checked again against the limit in force (BR-510). Otherwise an old
  lowering code could raise the limit with no 12 h wait.

Every step takes the customer lock first, the same lock a payment takes, so a payment sees the old limit
or the new one, never neither. A wrong code is committed before the error goes back, so five guesses sent
at once are checked at most three times.
"""

from datetime import datetime, timedelta
from decimal import Decimal
from functools import partial

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Max
from rest_framework.exceptions import NotFound, ValidationError

from payments import emails, otp, rules
from payments.errors import TransferRejected
from payments.models import LimitChange

WORRIED = "Worried about your account? Call 800-NOVA."


def _lock_customer(user) -> None:
    get_user_model().objects.select_for_update().get(pk=user.pk)


def _locked_change(user, change_id: int) -> LimitChange:
    change = LimitChange.objects.select_for_update().filter(owner=user, pk=change_id).first()
    if change is None:
        raise NotFound("Limit change not found.")  # someone else's id looks like a missing one
    return change


def request_change(user, amount: Decimal, now: datetime) -> LimitChange:
    """Email a code for a new limit. Nothing in force or scheduled changes until it is confirmed."""
    with transaction.atomic():
        _lock_customer(user)
        current = rules.daily_limit(user, now)
        if amount == current:
            raise ValidationError({"amount": ["That is already your daily limit."]})
        kind = LimitChange.Kind.RAISE if amount > current else LimitChange.Kind.LOWER
        asked_today = LimitChange.objects.filter(
            owner=user, kind=kind, created_at__gte=rules.start_of_day(now)
        ).count()
        if asked_today >= settings.NOVABANK["LIMIT_REQUESTS_PER_DAY"]:
            raise TransferRejected(
                "too_many_requests",
                f"You've asked for this {asked_today} times today. Try again tomorrow. {WORRIED}",
                429,
            )
        change = LimitChange.objects.create(
            owner=user,
            kind=kind,
            amount=amount,
            created_at=now,
            otp_expires_at=now + timedelta(minutes=settings.NOVABANK["OTP_MINUTES"]),
        )
        code = otp.new_code()
        change.otp_hash = otp.hash_code(otp.limit_subject(change.pk), code)
        change.save(update_fields=["otp_hash"])
        try:
            otp.send_limit_code(user.email, amount, code)
        except OSError as err:  # rolled back with the row: a request whose code never arrived isn't counted
            raise TransferRejected(
                "otp_not_sent",
                f"We couldn't send your code, so nothing changed. Your limit is still AED {current:,.2f}. "
                f"{WORRIED}",
                503,
            ) from err
    return change


def confirm_change(user, change_id: int, code: str, now: datetime) -> LimitChange:
    with transaction.atomic():
        _lock_customer(user)
        # `now` was read before the lock. Stamp this confirmation strictly AFTER any that committed before
        # it, or the lowering confirmed last loses to an earlier one: on an earlier stamp (found in review
        # of 1.4.0), and on an equal stamp too, because the tie then goes to the newer request's id.
        newest = LimitChange.objects.filter(owner=user).aggregate(newest=Max("confirmed_at"))["newest"]
        if newest and now <= newest:
            now = newest + timedelta(microseconds=1)
        change = _locked_change(user, change_id)
        error = _check_code(change, code, now)
        if error is None:
            error = _apply(user, change, now)
    if error:
        raise error  # after the commit: the wrong attempt or the cancellation is kept
    return change


def _check_code(change: LimitChange, code: str, now: datetime) -> TransferRejected | None:
    used_up = change.otp_attempts >= settings.NOVABANK["OTP_MAX_ATTEMPTS"]
    if change.state == LimitChange.State.CANCELLED and used_up:
        return TransferRejected("otp_locked", "Too many wrong codes. Please ask again.")
    if change.state != LimitChange.State.WAITING_FOR_CODE:
        return TransferRejected("limit_request_closed", "This request is no longer open. Please ask again.")
    if now > change.otp_expires_at:
        return TransferRejected("otp_expired", "This code has expired. Please ask again.")
    if otp.matches(otp.limit_subject(change.pk), code, change.otp_hash):
        return None
    change.otp_attempts += 1
    left = settings.NOVABANK["OTP_MAX_ATTEMPTS"] - change.otp_attempts
    if left <= 0:
        change.state, change.ended_at = LimitChange.State.CANCELLED, now
    change.save(update_fields=["otp_attempts", "state", "ended_at"])
    if left <= 0:
        return TransferRejected("otp_locked", "Too many wrong codes. Please ask again.")
    return TransferRejected("otp_invalid", f"That code is wrong. {left} attempt(s) left.")


def _apply(user, change: LimitChange, now: datetime) -> TransferRejected | None:
    current = rules.daily_limit(user, now)
    raising = change.kind == LimitChange.Kind.RAISE
    still_right_way = change.amount > current if raising else change.amount < current
    if not still_right_way:
        change.state, change.ended_at = LimitChange.State.CANCELLED, now
        change.save(update_fields=["state", "ended_at"])
        return TransferRejected(
            "limit_request_outdated", "Your limit changed in the meantime. Please ask again."
        )

    waiting_raise = LimitChange.objects.filter(
        owner=user, kind=LimitChange.Kind.RAISE, state=LimitChange.State.CONFIRMED, effective_at__gt=now
    )
    if change.kind == LimitChange.Kind.RAISE:
        waiting_raise.update(state=LimitChange.State.REPLACED, ended_at=now)
        change.effective_at = now + timedelta(hours=settings.NOVABANK["LIMIT_RAISE_HOURS"])
    else:
        waiting_raise.update(state=LimitChange.State.CANCELLED, ended_at=now)  # BR-504: at confirmation
        change.effective_at = now
    change.state, change.confirmed_at, change.otp_hash = LimitChange.State.CONFIRMED, now, ""
    change.save(update_fields=["state", "confirmed_at", "effective_at", "otp_hash"])
    # After the commit, and a failed email never undoes the change.
    transaction.on_commit(partial(emails.send_limit_changed, change.pk), robust=True)
    return None


def cancel_change(user, change_id: int, now: datetime) -> LimitChange:
    """Only a raise that hasn't started. No code: the limit in force doesn't change (Q15)."""
    with transaction.atomic():
        _lock_customer(user)
        change = _locked_change(user, change_id)
        if change.status_at(now) != "SCHEDULED":
            raise TransferRejected(
                "not_cancellable", "Only a raise that hasn't started yet can be cancelled.", 409
            )
        change.state, change.ended_at = LimitChange.State.CANCELLED, now
        change.save(update_fields=["state", "ended_at"])
        # Without a code, so tell the customer: someone with their session may have done it.
        transaction.on_commit(partial(emails.send_raise_cancelled, change.pk), robust=True)
    return change
