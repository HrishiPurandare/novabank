"""F4b: one email when the other bank's answer changes a payment's status, with the same words as the screen.

Sent after the database commit: a rolled-back answer sends nothing, and a mail server that is down never
undoes a refund (the status in the app is the truth, BR-214).
"""

import re
from datetime import timedelta

import pytest
from django.core import mail
from django.utils import timezone

from payments.iso20022 import build_pacs002
from tests.test_fees import ids, network, pay

SUBJECT_REJECTED = "NovaBank: your payment wasn't accepted"


@pytest.fixture
def everyday(make_account, user):
    return make_account(user, balance="1000.00", nickname="Everyday")


@pytest.fixture
def payee(user):
    from payments.models import Beneficiary

    return Beneficiary.objects.create(
        owner=user, name="Fatima Noor", iban="AE070331234567890123456", status="ACTIVE",
        activated_at=timezone.now() - timedelta(days=2),
    )  # fmt: skip


def answer(transfer, status, reason=None, msg_id=None):
    xml = build_pacs002(
        transfer,
        msg_id=msg_id or f"OTHR-{next(ids)}",
        created_at=timezone.now(),
        status=status,
        reason=reason,
    )
    return xml, network.receive_pacs002(xml, received_by="test", now=timezone.now())


@pytest.fixture
def deliver(django_capture_on_commit_callbacks):
    """Runs the after-commit email the way a real commit would."""

    def run(transfer, status, reason=None, msg_id=None):
        with django_capture_on_commit_callbacks(execute=True):
            return answer(transfer, status, reason, msg_id)

    return run


def test_a_system_failure_email_says_amount_and_fee_are_back(user, everyday, payee, deliver):
    transfer = pay(user, everyday, payee)
    deliver(transfer, "RJCT", "AB08")
    assert len(mail.outbox) == 1
    email = mail.outbox[0]
    assert email.to == [user.email]
    assert email.subject == SUBJECT_REJECTED
    assert "A technical problem stopped this payment. Nothing is wrong with your details." in email.body
    assert "AED 100.00 and the AED 2.00 fee are back in Everyday." in email.body
    assert transfer.reference in email.body and "Fatima Noor" in email.body


def test_a_wrong_account_email_says_the_fee_is_kept(user, everyday, payee, deliver):
    transfer = pay(user, everyday, payee)
    deliver(transfer, "RJCT", "AC01")
    body = mail.outbox[0].body
    assert "The other bank couldn't find this account." in body
    assert "AED 100.00 is back in Everyday. The AED 2.00 fee isn't returned." in body


def test_a_payment_without_a_fee_gets_the_first_sentence_only(user, everyday, payee, deliver):
    transfer = pay(user, everyday, payee)
    type(transfer).objects.filter(pk=transfer.pk).update(fee=0, fee_debit=None)  # as before the fee
    transfer.refresh_from_db()
    deliver(transfer, "RJCT", "AB08")
    body = mail.outbox[0].body
    assert "AED 100.00 is back in Everyday." in body and "fee" not in body


def test_a_completed_payment_gets_one_email(user, everyday, payee, deliver):
    transfer = pay(user, everyday, payee)
    deliver(transfer, "ACSC")
    assert [m.subject for m in mail.outbox] == ["NovaBank: your payment is complete"]
    assert "AED 100.00 to Fatima Noor is complete." in mail.outbox[0].body


@pytest.mark.parametrize("status", ["ACSP", "PDNG", "XXXX"])
def test_interim_and_unknown_codes_send_nothing(user, everyday, payee, deliver, status):
    deliver(pay(user, everyday, payee), status)
    assert mail.outbox == []


def test_a_repeated_or_late_answer_sends_nothing_more(user, everyday, payee, deliver):
    transfer = pay(user, everyday, payee)
    deliver(transfer, "RJCT", "AB08", msg_id="OTHR-SAME")
    deliver(transfer, "RJCT", "AB08", msg_id="OTHR-SAME")  # duplicate
    deliver(transfer, "RJCT", "AC01")  # second reason: flagged
    deliver(transfer, "ACSC")  # contradiction: flagged
    deliver(transfer, "ACSP")  # interim after final
    assert len(mail.outbox) == 1


def test_a_rolled_back_answer_sends_nothing(user, everyday, payee, django_capture_on_commit_callbacks):
    transfer = pay(user, everyday, payee)
    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        answer(transfer, "RJCT", "AB08")
    assert len(callbacks) == 1 and mail.outbox == []  # only sent when the commit happens


def test_a_mail_server_that_is_down_never_undoes_the_refund(
    user, everyday, payee, deliver, monkeypatch, caplog
):
    def down(*args, **kwargs):
        raise ConnectionRefusedError("mail server down")

    monkeypatch.setattr("payments.emails.send_mail", down)
    transfer = pay(user, everyday, payee)
    _, result = deliver(transfer, "RJCT", "AB08")
    transfer.refresh_from_db()
    assert result.outcome == "applied" and transfer.status == "REJECTED"
    everyday.refresh_from_db()
    assert everyday.balance == 1000
    assert "result email" in caplog.text and transfer.reference in caplog.text


def test_compliance_unstated_and_unknown_codes_send_identical_emails(make_user, make_account, payee, deliver):
    """RR04 must never be told apart from MS03 or an unknown code, in the email either."""
    from payments.models import Beneficiary

    bodies = []
    for code in ["RR04", "MS03", "ZZ99"]:
        customer = make_user(email=f"{code.lower()}@example.com", full_name="Same Name")
        account = make_account(customer, balance="1000.00", nickname="Everyday")
        beneficiary = Beneficiary.objects.create(
            owner=customer, name="Fatima Noor", iban=payee.iban, status="ACTIVE",
            activated_at=timezone.now() - timedelta(days=2),
        )  # fmt: skip
        transfer = pay(customer, account, beneficiary)
        deliver(transfer, "RJCT", code)
        email = mail.outbox[-1]
        bodies.append((email.subject, re.sub(r"TRF\w+", "REF", email.body)))
    assert bodies[0] == bodies[1] == bodies[2]
    assert "The other bank didn't accept this payment." in bodies[0][1]
