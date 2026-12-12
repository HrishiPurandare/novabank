"""The customer's emails after a change: a payment's status (F4b) and their daily limit (F5a).

The words are the screen's (`frontend/src/app/core/payment-status.ts`), built only from values stored with
the payment, so RR04, MS03 and an unknown code give the same email. Sent after the commit; if the mail
server fails, the failure is logged and the payment stays as it is: the status in the app is the truth.
"""

import logging

from django.conf import settings
from django.core.mail import send_mail

from payments import reasons, rules
from payments.models import LimitChange, Transfer

logger = logging.getLogger(__name__)

REASON_TEXT = {
    "account_not_found": "The other bank couldn't find this account. "
    "Check the IBAN with the person you're paying.",
    "account_closed": "The account you paid is closed.",
    "account_blocked": "The other bank can't accept money for this account.",
    "technical_problem": "A technical problem stopped this payment. Nothing is wrong with your details.",
    "not_accepted": "The other bank didn't accept this payment.",
}


def aed(amount) -> str:
    return f"AED {amount:,.2f}"


def refund_sentence(transfer: Transfer, account_name: str) -> str:
    """The same three cases as the screen: fee back, fee kept, or no fee at all."""
    if transfer.fee == 0:
        return f"{aed(transfer.amount)} is back in {account_name}."
    if transfer.fee_refund_id is not None:
        return f"{aed(transfer.amount)} and the {aed(transfer.fee)} fee are back in {account_name}."
    return f"{aed(transfer.amount)} is back in {account_name}. The {aed(transfer.fee)} fee isn't returned."


def send_result(transfer_id: int) -> None:
    transfer = Transfer.objects.select_related("owner", "from_account").get(pk=transfer_id)
    account = transfer.from_account
    account_name = account.nickname or account.get_type_display()
    payment = f"{aed(transfer.amount)} to {transfer.creditor_name}"
    if transfer.status == Transfer.Status.COMPLETED:
        subject = "NovaBank: your payment is complete"
        lines = [f"Your payment of {payment} is complete."]
    else:
        subject = "NovaBank: your payment wasn't accepted"
        reason = reasons.customer_reason(transfer.rejection_cause, transfer.reason_code)
        lines = [
            f"Your payment of {payment} wasn't accepted.",
            f"{REASON_TEXT[reason]} {refund_sentence(transfer, account_name)}",
        ]
    lines.append(f"Reference: {transfer.reference}")
    try:
        send_mail(
            subject=subject,
            message="\n\n".join(lines),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[transfer.owner.email],
        )
    except Exception:  # noqa: BLE001 - any mail failure: log it, never undo the payment's result
        logger.exception("Payment result email not sent for %s", transfer.reference)


def send_limit_changed(change_id: int) -> None:
    """After a confirmed limit change. A raise says when it starts, so someone who didn't ask can stop it."""
    change = LimitChange.objects.select_related("owner").get(pk=change_id)
    if change.kind == LimitChange.Kind.RAISE:
        starts = change.effective_at.astimezone(rules.DUBAI)
        subject = "NovaBank: your daily limit is changing"
        body = (
            f"Your daily limit changes to {aed(change.amount)} on {starts:%-d %b %Y at %H:%M} (Dubai time). "
            "Not you? Call 800-NOVA."
        )
    else:
        subject = f"NovaBank: your daily limit is now {aed(change.amount)}"
        body = f"Your daily limit is now {aed(change.amount)}. Not you? Call 800-NOVA."
    try:
        send_mail(
            subject=subject,
            message=body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[change.owner.email],
        )
    except Exception:  # noqa: BLE001 - a mail failure never undoes the change: the app shows the truth
        logger.exception("Limit change email not sent for change %s", change.pk)


def send_raise_cancelled(change_id: int) -> None:
    change = LimitChange.objects.select_related("owner").get(pk=change_id)
    stays = rules.daily_limit(change.owner, change.ended_at)
    try:
        send_mail(
            subject="NovaBank: your daily limit raise was cancelled",
            message=(
                f"Your raise to {aed(change.amount)} was cancelled. Your daily limit stays {aed(stays)}. "
                "Not you? Call 800-NOVA."
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[change.owner.email],
        )
    except Exception:  # noqa: BLE001 - a mail failure never undoes the cancellation
        logger.exception("Limit cancellation email not sent for change %s", change.pk)
