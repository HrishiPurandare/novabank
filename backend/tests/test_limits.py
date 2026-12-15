"""F5a: the customer's own daily limit (BR-501 to BR-511, approved 2026-12-03 "OTP always").

Raise: ask, code, confirm, then it starts exactly 12 h later. Lower: ask, code, confirm, at once.
Every change is a row that is never deleted; the limit in force is worked out from the rows and the time.
"""

import re
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from django.utils import timezone

from payments import limits, otp, rules
from payments.errors import TransferRejected
from payments.models import Beneficiary, LimitChange
from tests.conftest import PASSWORD

DUBAI = ZoneInfo("Asia/Dubai")
NINE = datetime(2026, 12, 13, 9, 0, tzinfo=DUBAI)
URL = "/api/limits/"


def at(hours=0, minutes=0, seconds=0):
    return NINE + timedelta(hours=hours, minutes=minutes, seconds=seconds)


def last_code(mailoutbox) -> str:
    return re.search(r"is (\d{6})", mailoutbox[-1].body).group(1)


def ask(user, amount, now=NINE):
    return limits.request_change(user, Decimal(amount), now)


def ask_and_confirm(user, amount, mailoutbox, now=NINE, confirm_at=None):
    change = ask(user, amount, now)
    return limits.confirm_change(user, change.pk, last_code(mailoutbox), confirm_at or now)


def code_of(call) -> str:
    with pytest.raises(TransferRejected) as caught:
        call()
    return caught.value.detail["code"]


# ---------- the limit in force ----------


def test_without_any_change_the_limit_is_the_default(user):
    assert rules.daily_limit(user, NINE) == Decimal("50000.00")


def test_a_raise_starts_exactly_12_hours_after_its_code_is_confirmed(user, mailoutbox):
    ask_and_confirm(user, "250000", mailoutbox)
    assert rules.daily_limit(user, at(11, 59, 59)) == Decimal("50000.00")
    assert rules.daily_limit(user, at(12)) == Decimal("250000.00")


def test_a_raise_confirmed_at_18_00_starts_at_06_00_the_next_day(user, mailoutbox):
    evening = datetime(2026, 12, 13, 18, 0, tzinfo=DUBAI)
    change = ask_and_confirm(user, "100000", mailoutbox, now=evening)
    assert change.effective_at == datetime(2026, 12, 14, 6, 0, tzinfo=DUBAI)
    assert rules.daily_limit(user, datetime(2026, 12, 14, 0, 0, tzinfo=DUBAI)) == Decimal("50000.00")
    assert rules.daily_limit(user, datetime(2026, 12, 14, 6, 0, tzinfo=DUBAI)) == Decimal("100000.00")


def test_the_raise_is_counted_from_the_confirmation_not_the_request(user, mailoutbox):
    change = ask(user, "100000", NINE)
    limits.confirm_change(user, change.pk, last_code(mailoutbox), at(minutes=4))
    assert rules.daily_limit(user, at(12)) == Decimal("50000.00")
    assert rules.daily_limit(user, at(12, 4)) == Decimal("100000.00")


def test_a_lowering_applies_the_moment_its_code_is_confirmed(user, mailoutbox):
    ask_and_confirm(user, "10000", mailoutbox)
    assert rules.daily_limit(user, NINE) == Decimal("10000.00")


def test_a_lowering_not_confirmed_yet_changes_nothing(user, mailoutbox):
    ask(user, "10000")
    assert rules.daily_limit(user, at(minutes=1)) == Decimal("50000.00")


def test_zero_blocks_payments_to_other_people(user, mailoutbox):
    ask_and_confirm(user, "0", mailoutbox)
    assert rules.daily_limit(user, NINE) == Decimal("0.00")


# ---------- asking ----------


@pytest.mark.parametrize("amount", ["250001", "250000.50", "-1", "10.5", "abc", ""])
def test_bad_amounts_are_field_errors_and_email_no_code(auth_api, mailoutbox, amount):
    response = auth_api.post(f"{URL}changes/", {"amount": amount}, format="json")
    assert response.status_code == 400
    assert "amount" in response.json()
    assert mailoutbox == [] and not LimitChange.objects.exists()


def test_asking_for_the_present_limit_is_a_field_error(auth_api, mailoutbox):
    response = auth_api.post(f"{URL}changes/", {"amount": "50000"}, format="json")
    assert response.status_code == 400
    assert response.json()["amount"] == ["That is already your daily limit."]
    assert mailoutbox == []


def test_asking_emails_a_code_and_answers_waiting(auth_api, mailoutbox):
    response = auth_api.post(f"{URL}changes/", {"amount": "250000"}, format="json")
    assert response.status_code == 201
    body = response.json()
    assert body["kind"] == "RAISE" and body["status"] == "WAITING_FOR_CODE"
    assert body["amount"] == "250000.00"
    assert len(mailoutbox) == 1
    assert mailoutbox[0].subject == "NovaBank: confirm your daily limit change"
    assert "NovaBank will never ask for this code by phone." in mailoutbox[0].body
    assert "AED 250,000.00" in mailoutbox[0].body


def test_asking_for_less_is_a_lowering(user, mailoutbox):
    assert ask(user, "10000").kind == "LOWER"


def test_only_a_hash_of_the_code_is_stored(user, mailoutbox):
    change = ask(user, "10000")
    assert last_code(mailoutbox) not in change.otp_hash and len(change.otp_hash) == 64


@pytest.mark.parametrize(("amount", "kind"), [("100000", "raise"), ("10000", "lowering")])
def test_if_the_code_cannot_be_sent_nothing_is_saved_and_nothing_is_used_up(
    user, mailoutbox, monkeypatch, amount, kind
):
    import smtplib

    def mail_server_down(*args, **kwargs):
        raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")

    monkeypatch.setattr(otp, "send_mail", mail_server_down)
    with pytest.raises(TransferRejected) as caught:
        ask(user, amount)
    assert caught.value.detail["code"] == "otp_not_sent"
    assert caught.value.status_code == 503
    assert "Worried about your account? Call 800-NOVA" in caught.value.detail["detail"]
    assert not LimitChange.objects.exists()
    assert rules.daily_limit(user, NINE) == Decimal("50000.00")

    monkeypatch.undo()
    for minute in range(5):  # the failed one didn't count: five more are allowed
        ask(user, amount, at(minutes=minute))


def test_a_sixth_raise_is_refused_a_lowering_is_still_allowed_and_tomorrow_a_raise_again(user, mailoutbox):
    for minute in range(5):
        ask(user, "100000", at(minutes=minute))
    sent = len(mailoutbox)
    with pytest.raises(TransferRejected) as caught:
        ask(user, "100000", at(minutes=6))
    assert caught.value.detail["code"] == "too_many_requests"
    assert caught.value.status_code == 429
    assert caught.value.detail["detail"] == (
        "You've asked for this 5 times today. Try again tomorrow. Worried about your account? Call 800-NOVA."
    )
    assert len(mailoutbox) == sent  # no code

    ask(user, "10000", at(minutes=7))  # lowerings are counted separately
    tomorrow = datetime(2026, 12, 14, 0, 0, tzinfo=DUBAI)
    ask(user, "100000", tomorrow)  # a new Dubai day


def test_a_sixth_lowering_is_refused(user, mailoutbox):
    for minute in range(5):
        ask(user, "10000", at(minutes=minute))
    assert code_of(lambda: ask(user, "10000", at(minutes=6))) == "too_many_requests"


def test_requests_are_counted_by_the_dubai_day(user, mailoutbox):
    late = datetime(2026, 12, 13, 23, 59, tzinfo=DUBAI)  # 19:59 UTC: still the 13th in UTC too
    for minute in range(5):
        ask(user, "100000", late - timedelta(minutes=minute))
    assert code_of(lambda: ask(user, "100000", late)) == "too_many_requests"
    ask(user, "100000", datetime(2026, 12, 14, 0, 0, tzinfo=DUBAI))  # 20:00 UTC on the 13th


# ---------- confirming ----------


@pytest.mark.parametrize("amount", ["100000", "10000"])
def test_three_wrong_codes_cancel_the_request_and_the_old_limit_stays(user, mailoutbox, amount):
    change = ask(user, amount)
    right = last_code(mailoutbox)
    wrong = "000000" if right != "000000" else "111111"
    assert code_of(lambda: limits.confirm_change(user, change.pk, wrong, NINE)) == "otp_invalid"
    assert code_of(lambda: limits.confirm_change(user, change.pk, wrong, NINE)) == "otp_invalid"
    assert code_of(lambda: limits.confirm_change(user, change.pk, wrong, NINE)) == "otp_locked"
    change.refresh_from_db()
    assert change.state == "CANCELLED" and change.otp_attempts == 3
    assert code_of(lambda: limits.confirm_change(user, change.pk, right, NINE)) == "otp_locked"
    assert rules.daily_limit(user, at(13)) == Decimal("50000.00")


def test_a_wrong_code_says_how_many_attempts_are_left(user, mailoutbox):
    change = ask(user, "10000")
    wrong = "000000" if last_code(mailoutbox) != "000000" else "111111"
    with pytest.raises(TransferRejected) as caught:
        limits.confirm_change(user, change.pk, wrong, NINE)
    assert caught.value.detail["detail"] == "That code is wrong. 2 attempt(s) left."


@pytest.mark.parametrize("amount", ["100000", "10000"])
def test_the_right_code_after_5_minutes_has_expired_and_changes_nothing(user, mailoutbox, amount):
    change = ask(user, amount)
    code = last_code(mailoutbox)
    assert code_of(lambda: limits.confirm_change(user, change.pk, code, at(minutes=5, seconds=1))) == (
        "otp_expired"
    )
    assert rules.daily_limit(user, at(13)) == Decimal("50000.00")


def test_a_payee_code_does_not_work_for_a_limit(user, mailoutbox):
    payee = Beneficiary.objects.create(owner=user, name="Rohit Patil", iban="AE070331234567890123456")
    change = ask(user, "10000")
    payee_code = "123456" if last_code(mailoutbox) != "123456" else "654321"
    payee.otp_hash = otp.hash_code(payee.pk, payee_code)
    payee.save()
    # Same id, same code, other purpose: still a wrong code.
    change.otp_hash = otp.hash_code(change.pk, payee_code)
    change.save()
    assert code_of(lambda: limits.confirm_change(user, change.pk, payee_code, NINE)) == "otp_invalid"


def test_confirming_twice_is_refused(user, mailoutbox):
    change = ask(user, "10000")
    code = last_code(mailoutbox)
    limits.confirm_change(user, change.pk, code, NINE)
    assert code_of(lambda: limits.confirm_change(user, change.pk, code, NINE)) == "limit_request_closed"


def test_a_second_confirmed_raise_replaces_the_first_and_waits_a_full_12_hours(user, mailoutbox):
    first = ask_and_confirm(user, "100000", mailoutbox)
    second = ask(user, "200000", at(1))
    first.refresh_from_db()
    assert first.state == "CONFIRMED"  # keeps its time until the second is confirmed
    limits.confirm_change(user, second.pk, last_code(mailoutbox), at(1, 1))
    first.refresh_from_db()
    assert first.state == "REPLACED"
    assert rules.daily_limit(user, at(12)) == Decimal("50000.00")  # the first never starts
    assert rules.daily_limit(user, at(13, 0, 59)) == Decimal("50000.00")  # a full 12 h from 10:01
    assert rules.daily_limit(user, at(13, 1)) == Decimal("200000.00")


def test_an_outdated_raise_is_cancelled(user, mailoutbox):
    ask_and_confirm(user, "100000", mailoutbox)  # starts at 21:00
    late_request = ask(user, "80000", at(11, 58))
    code = last_code(mailoutbox)
    # 21:00:30: the 100,000 is in force while the 80,000 waits for its code.
    assert code_of(lambda: limits.confirm_change(user, late_request.pk, code, at(12, 0, 30))) == (
        "limit_request_outdated"
    )
    late_request.refresh_from_db()
    assert late_request.state == "CANCELLED"
    assert rules.daily_limit(user, at(13)) == Decimal("100000.00")


def test_an_outdated_lowering_is_cancelled(user, mailoutbox):
    forty = ask(user, "40000")
    forty_code = last_code(mailoutbox)
    ask_and_confirm(user, "30000", mailoutbox, now=at(minutes=1))
    with pytest.raises(TransferRejected) as caught:
        limits.confirm_change(user, forty.pk, forty_code, at(minutes=2))
    assert caught.value.detail == {
        "code": "limit_request_outdated",
        "detail": "Your limit changed in the meantime. Please ask again.",
    }
    assert rules.daily_limit(user, at(minutes=3)) == Decimal("30000.00")


def test_a_scheduled_raise_lives_until_a_lowering_is_confirmed(user, mailoutbox):
    raise_ = ask_and_confirm(user, "200000", mailoutbox)
    lowering = ask(user, "20000", at(1))
    raise_.refresh_from_db()
    assert raise_.state == "CONFIRMED"  # asking changes nothing
    limits.confirm_change(user, lowering.pk, last_code(mailoutbox), at(1, 1))
    raise_.refresh_from_db()
    assert raise_.state == "CANCELLED"
    assert rules.daily_limit(user, at(1, 1)) == Decimal("20000.00")
    assert rules.daily_limit(user, at(13)) == Decimal("20000.00")  # and no raise later


def test_a_raise_that_started_first_is_lowered_at_once(user, mailoutbox):
    ask_and_confirm(user, "200000", mailoutbox)
    lowering = ask(user, "20000", at(11, 59))
    limits.confirm_change(user, lowering.pk, last_code(mailoutbox), at(12, 1))  # raise started at 21:00
    assert rules.daily_limit(user, at(12, 1)) == Decimal("20000.00")


# ---------- cancelling ----------


def test_a_scheduled_raise_is_cancelled_without_a_code_and_stays_off(user, mailoutbox):
    change = ask_and_confirm(user, "200000", mailoutbox)
    sent = len(mailoutbox)
    limits.cancel_change(user, change.pk, at(1))
    change.refresh_from_db()
    assert change.state == "CANCELLED"
    assert rules.daily_limit(user, at(13)) == Decimal("50000.00")
    assert len(mailoutbox) == sent


def test_only_a_scheduled_raise_can_be_cancelled(user, mailoutbox):
    started = ask_and_confirm(user, "200000", mailoutbox)
    assert code_of(lambda: limits.cancel_change(user, started.pk, at(12))) == "not_cancellable"
    waiting = ask(user, "10000", at(13))
    assert code_of(lambda: limits.cancel_change(user, waiting.pk, at(13))) == "not_cancellable"


def test_cancelling_does_not_use_up_a_request(user, mailoutbox):
    for minute in range(4):
        change = ask_and_confirm(user, "100000", mailoutbox, now=at(minutes=minute))
        limits.cancel_change(user, change.pk, at(minutes=minute, seconds=30))
    ask(user, "100000", at(minutes=5))  # the fifth request of the day


# ---------- emails after a change ----------


def test_a_confirmed_raise_emails_when_it_starts(user, mailoutbox, django_capture_on_commit_callbacks):
    change = ask(user, "250000")
    with django_capture_on_commit_callbacks(execute=True):
        limits.confirm_change(user, change.pk, last_code(mailoutbox), NINE)
    assert mailoutbox[-1].subject == "NovaBank: your daily limit is changing"
    assert mailoutbox[-1].body.startswith(
        "Your daily limit changes to AED 250,000.00 on 13 Dec 2026 at 21:00 (Dubai time). "
        "Not you? Call 800-NOVA."
    )


def test_a_confirmed_lowering_emails_the_new_limit(user, mailoutbox, django_capture_on_commit_callbacks):
    change = ask(user, "10000")
    with django_capture_on_commit_callbacks(execute=True):
        limits.confirm_change(user, change.pk, last_code(mailoutbox), NINE)
    assert mailoutbox[-1].subject == "NovaBank: your daily limit is now AED 10,000.00"
    assert mailoutbox[-1].body.startswith("Your daily limit is now AED 10,000.00.")


def test_a_failed_confirmation_email_does_not_undo_the_change(
    user, mailoutbox, monkeypatch, django_capture_on_commit_callbacks
):
    import smtplib

    from payments import emails

    change = ask(user, "10000")
    code = last_code(mailoutbox)

    def mail_server_down(*args, **kwargs):
        raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")

    monkeypatch.setattr(emails, "send_mail", mail_server_down)
    with django_capture_on_commit_callbacks(execute=True):
        limits.confirm_change(user, change.pk, code, NINE)
    assert rules.daily_limit(user, NINE) == Decimal("10000.00")


# ---------- payments against the limit ----------


@pytest.fixture
def account(make_account, user):
    return make_account(user, balance="300000.00")


@pytest.fixture
def trusted_payee(user):
    return Beneficiary.objects.create(
        owner=user,
        name="Rohit Patil",
        iban="AE070331234567890123456",
        status="ACTIVE",
        activated_at=timezone.now() - timedelta(days=3),
    )


def pay(user, account, payee, amount, now, key):
    from payments import services

    data = {"from_account": account.pk, "beneficiary": payee.pk, "amount": Decimal(amount)}
    return services.create_transfer(user, data, idempotency_key=key, now=now)


def test_a_raised_limit_allows_more_but_only_once_it_has_started(user, account, trusted_payee, mailoutbox):
    now = timezone.now()
    ask_and_confirm(user, "250000", mailoutbox, now=now - timedelta(hours=12))
    pay(user, account, trusted_payee, "50000.01", now, "a")


def test_a_raise_not_started_yet_still_refuses(user, account, trusted_payee, mailoutbox):
    now = timezone.now()
    ask_and_confirm(user, "250000", mailoutbox, now=now - timedelta(hours=11, minutes=59, seconds=59))
    assert code_of(lambda: pay(user, account, trusted_payee, "50000.01", now, "a")) == "daily_limit_exceeded"


def test_lowering_below_todays_use_leaves_nothing_and_never_a_negative_amount(
    user, account, trusted_payee, mailoutbox
):
    now = timezone.now()
    pay(user, account, trusted_payee, "30000.00", now, "a")
    ask_and_confirm(user, "10000", mailoutbox, now=now)
    with pytest.raises(TransferRejected) as caught:
        pay(user, account, trusted_payee, "0.01", now, "b")
    assert caught.value.detail["detail"] == (
        "This would exceed your daily limit. You can send AED 0.00 more today."
    )


def test_a_lowering_waiting_for_its_code_does_not_apply(user, account, trusted_payee, mailoutbox):
    now = timezone.now()
    ask(user, "10000", now)
    pay(user, account, trusted_payee, "10000.01", now, "a")


def test_a_raised_limit_does_not_lift_the_new_payee_limit(user, account, mailoutbox):
    now = timezone.now()
    ask_and_confirm(user, "250000", mailoutbox, now=now - timedelta(hours=13))
    new_payee = Beneficiary.objects.create(
        owner=user, name="Aniket Kulkarni", iban="AE070331234567890123457", status="ACTIVE", activated_at=now
    )
    assert code_of(lambda: pay(user, account, new_payee, "10000.01", now, "a")) == "new_beneficiary_limit"


# ---------- API ----------


def test_the_limits_page_shows_limit_used_and_left(auth_api, user, account, trusted_payee, make_account):
    from payments import services

    now = timezone.now()
    pay(user, account, trusted_payee, "12000.00", now, "a")
    savings = make_account(user, type="SAVINGS")
    own = {"from_account": account.pk, "to_account": savings.pk, "amount": Decimal("5000.00")}
    services.create_transfer(user, own, idempotency_key="b", now=now)  # own accounts don't count
    assert auth_api.get(URL).json() == {
        "daily_limit": "50000.00",
        "used_today": "12000.00",
        "left_today": "38000.00",
        "maximum": "250000.00",
        "scheduled": None,
    }


def test_the_limits_page_shows_a_scheduled_raise(auth_api, user, mailoutbox):
    response = auth_api.post(f"{URL}changes/", {"amount": "250000"}, format="json")
    change_id = response.json()["id"]
    confirmed = auth_api.post(
        f"{URL}changes/{change_id}/confirm/", {"otp": last_code(mailoutbox)}, format="json"
    )
    assert confirmed.status_code == 200
    assert confirmed.json()["status"] == "SCHEDULED"
    scheduled = auth_api.get(URL).json()["scheduled"]
    assert scheduled["id"] == change_id and scheduled["amount"] == "250000.00"
    assert scheduled["starts_at"] == confirmed.json()["effective_at"]

    cancelled = auth_api.post(f"{URL}changes/{change_id}/cancel/")
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "CANCELLED"
    assert auth_api.get(URL).json()["scheduled"] is None


def test_a_confirmed_lowering_is_active(auth_api, mailoutbox):
    change_id = auth_api.post(f"{URL}changes/", {"amount": "10000"}, format="json").json()["id"]
    confirmed = auth_api.post(
        f"{URL}changes/{change_id}/confirm/", {"otp": last_code(mailoutbox)}, format="json"
    )
    assert confirmed.json()["status"] == "ACTIVE"
    assert auth_api.get(URL).json()["daily_limit"] == "10000.00"


def test_the_otp_must_be_six_digits(auth_api, mailoutbox):
    change_id = auth_api.post(f"{URL}changes/", {"amount": "10000"}, format="json").json()["id"]
    response = auth_api.post(f"{URL}changes/{change_id}/confirm/", {"otp": "12345"}, format="json")
    assert response.status_code == 400 and "otp" in response.json()


def test_another_customer_can_neither_see_nor_change_my_requests(api, user, make_user, mailoutbox):
    mine = ask(user, "10000", timezone.now())
    code = last_code(mailoutbox)
    aniket = make_user(email="aniket@example.com", full_name="Aniket Kulkarni")
    token = api.post("/api/auth/login/", {"email": aniket.email, "password": PASSWORD}, format="json")
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {token.data['access']}")
    assert api.post(f"{URL}changes/{mine.pk}/confirm/", {"otp": code}, format="json").status_code == 404
    assert api.post(f"{URL}changes/{mine.pk}/cancel/").status_code == 404
    assert api.get(URL).json()["daily_limit"] == "50000.00"
    mine.refresh_from_db()
    assert mine.state == "WAITING_FOR_CODE" and mine.otp_attempts == 0
    assert rules.daily_limit(user, timezone.now()) == Decimal("50000.00")


def test_the_lowering_confirmed_last_wins_even_if_it_read_the_clock_first(user, mailoutbox):
    """Found in review: two confirms queue on the customer lock in the opposite order to the times they
    read. The one that commits last must win, or the customer is told 30,000 while 40,000 stays in force."""
    forty = ask(user, "40000")
    forty_code = last_code(mailoutbox)
    thirty = ask(user, "30000", at(seconds=1))
    thirty_code = last_code(mailoutbox)
    limits.confirm_change(user, forty.pk, forty_code, at(seconds=3))
    limits.confirm_change(user, thirty.pk, thirty_code, at(seconds=2))  # read its clock first, locked second
    assert rules.daily_limit(user, at(seconds=10)) == Decimal("30000.00")


def test_the_lowering_confirmed_last_wins_whichever_was_asked_for_first(user, mailoutbox):
    """Found in review of 1.4.0: the mirror of the test above. With the same stamp, the tie went to the
    newer request (higher id), so 40,000 stayed in force while the customer was told 30,000."""
    thirty = ask(user, "30000")
    thirty_code = last_code(mailoutbox)
    forty = ask(user, "40000", at(seconds=1))
    forty_code = last_code(mailoutbox)
    limits.confirm_change(user, forty.pk, forty_code, at(seconds=3))
    limits.confirm_change(user, thirty.pk, thirty_code, at(seconds=2))  # read its clock first, locked second
    assert rules.daily_limit(user, at(seconds=10)) == Decimal("30000.00")


def test_a_limit_code_does_not_work_for_a_payee(user):
    from payments import services

    payee = Beneficiary.objects.create(
        owner=user, name="Rohit Patil", iban="AE070331234567890123456",
        otp_hash=otp.hash_code(otp.limit_subject(1), "123456"), otp_expires_at=NINE + timedelta(minutes=5),
    )  # fmt: skip
    assert code_of(lambda: services.confirm_beneficiary(payee, "123456", NINE)) == "otp_invalid"


def test_cancelling_a_raise_emails_the_customer(user, mailoutbox, django_capture_on_commit_callbacks):
    change = ask_and_confirm(user, "200000", mailoutbox)
    with django_capture_on_commit_callbacks(execute=True):
        limits.cancel_change(user, change.pk, at(1))
    assert mailoutbox[-1].subject == "NovaBank: your daily limit raise was cancelled"
    assert mailoutbox[-1].body == (
        "Your raise to AED 200,000.00 was cancelled. Your daily limit stays AED 50,000.00. "
        "Not you? Call 800-NOVA."
    )


def test_confirming_a_payee_deleted_meanwhile_is_not_found(user):
    from rest_framework.exceptions import NotFound

    from payments import services

    payee = Beneficiary.objects.create(owner=user, name="Rohit Patil", iban="AE070331234567890123456")
    Beneficiary.objects.filter(pk=payee.pk).delete()
    with pytest.raises(NotFound):
        services.confirm_beneficiary(payee, "123456", NINE)
