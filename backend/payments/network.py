"""The other bank's answer: one door, `receive_pacs002`, for the endpoint and the simulator alike.

Every message is kept (`NetworkMessage`), applied at most once, and only to the payment it names.
A rejection gives the money back in the same database transaction as the status change, so there is
never a REJECTED payment without its refund, or a refund without REJECTED (the database checks it too).
"""

import hashlib
import logging
from dataclasses import dataclass
from datetime import datetime
from functools import partial

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction

from banking.models import Account, Transaction
from payments import emails, iso20022, reasons
from payments.models import NetworkMessage, Transfer

logger = logging.getLogger(__name__)

COMPLETED_CODES = {"ACSC", "ACCC"}  # settled; ACCC also credited to the payee. Shown as "Completed".
REJECTED_CODE = "RJCT"
INTERIM_CODES = {"ACTC", "ACCP", "ACSP", "ACWP", "PDNG"}  # still on its way: recorded, nothing changes
Outcome = NetworkMessage.Outcome


@dataclass(frozen=True)
class Result:
    outcome: str  # applied, noted, duplicate, no_effect, flagged, refused
    code: str | None = None  # why it was flagged or refused, for the HTTP answer
    transfer: Transfer | None = None
    detail: str = ""  # what was wrong with a refused message, for the operator


def receive_pacs002(
    xml: bytes, *, received_by: str, now: datetime, deliverer_id: int | None = None
) -> Result:
    """`deliverer_id`: the staff member delivering it, who may not answer their own payment (the command
    runs with server access and passes None)."""
    # 1. Read it. Nothing in a message is used before it passes.
    try:
        report = iso20022.parse_pacs002(xml)
    except iso20022.MessageInvalid as error:
        kept = xml if isinstance(xml, bytes) and len(xml) <= iso20022.MAX_INBOUND_BYTES else b""
        _refuse(kept, xml, error.code, error.detail, received_by, now)
        return Result("refused", error.code, detail=error.detail)

    # 2. Find the payment it answers: only a payment to another bank, and every id it gives must match.
    transfer = Transfer.objects.filter(uetr=report.uetr, kind=Transfer.Kind.LOCAL).first()
    if transfer is None or not _names(report, transfer):
        _refuse(
            xml, xml, "unknown_payment", "No payment to another bank matches it.", received_by, now, report
        )
        return Result("refused", "unknown_payment")
    if deliverer_id is not None and transfer.owner_id == deliverer_id:
        _refuse(
            xml,
            xml,
            "own_payment",
            "Staff can't deliver a result for their own payment.",
            received_by,
            now,
            report,
        )
        return Result("refused", "own_payment")

    try:
        return _apply(xml, report, transfer.pk, received_by, now)
    except IntegrityError:
        # The same MsgId was stored by a parallel delivery between our check and our insert: answer as
        # if it had arrived first, which is what step 4 does now that the row exists.
        return _apply(xml, report, transfer.pk, received_by, now)


def _names(report: iso20022.StatusReport, transfer: Transfer) -> bool:
    optional_ids = [
        (report.end_to_end_id, transfer.reference),
        (report.original_msg_id, f"MSG-{transfer.reference}"),  # the pacs.008's MsgId, never an enquiry's
        (report.original_msg_name, iso20022.PACS008_NAME),
    ]
    return all(given is None or given == expected for given, expected in optional_ids)


@transaction.atomic
def _apply(
    xml: bytes, report: iso20022.StatusReport, transfer_id: int, received_by: str, now: datetime
) -> Result:
    # 3. Locks in the same order as a payment: customer, then account, then the payment itself.
    owner_id, account_id = Transfer.objects.values_list("owner_id", "from_account_id").get(pk=transfer_id)
    get_user_model().objects.select_for_update().get(pk=owner_id)
    account = Account.objects.select_for_update().get(pk=account_id)
    transfer = Transfer.objects.select_for_update().get(pk=transfer_id)

    # 4. Seen before? The same bytes: no second effect. Other bytes under the same MsgId: refused.
    digest = hashlib.sha256(xml).hexdigest()
    seen = NetworkMessage.objects.filter(direction="IN", msg_id=report.msg_id).exclude(
        outcome=Outcome.REFUSED
    )
    if earlier := seen.first():
        if earlier.sha256 == digest:  # repeat the first answer: a flagged message stays flagged
            return Result("duplicate", earlier.detail or None, transfer)
        _store(xml, digest, report, transfer, Outcome.REFUSED, "msg_id_reused", received_by, now)
        return Result("refused", "msg_id_reused", transfer)

    status = report.tx_status
    known = status in COMPLETED_CODES or status == REJECTED_CODE or status in INTERIM_CODES

    # 5. Already final: nothing moves any more. Only a contradiction is flagged for staff.
    if transfer.status != Transfer.Status.PENDING:
        outcome, code = _after_final(transfer, status, report.reason_code, known)
        _store(xml, digest, report, transfer, outcome, code or "", received_by, now)
        return Result("flagged" if outcome == Outcome.FLAGGED else "no_effect", code, transfer)

    # 6. Pending: apply it.
    if not known:
        _store(xml, digest, report, transfer, Outcome.FLAGGED, "unknown_status", received_by, now)
        return Result("flagged", "unknown_status", transfer)
    if status in INTERIM_CODES:
        _store(xml, digest, report, transfer, Outcome.NOTED, "", received_by, now)
        return Result("noted", transfer=transfer)
    if status in COMPLETED_CODES:
        transfer.status = Transfer.Status.COMPLETED
        transfer.status_changed_at = now
        transfer.save(update_fields=["status", "status_changed_at"])
    else:
        _reject(transfer, account, report.reason_code, now)
    # 7. Kept in the same transaction: a crash before commit leaves nothing, and a redelivery works.
    _store(xml, digest, report, transfer, Outcome.APPLIED, "", received_by, now)
    # 8. One email per change of status, only once the change is committed. A crash between the commit
    # and the email loses the email, never the refund (BR-214).
    transaction.on_commit(partial(emails.send_result, transfer.pk), robust=True)
    return Result("applied", transfer=transfer)


def _after_final(transfer: Transfer, status: str, reason_code: str, known: bool) -> tuple[str, str | None]:
    if not known:
        return Outcome.FLAGGED, "unknown_status"
    if status in INTERIM_CODES:
        return Outcome.NO_EFFECT, None
    completed = transfer.status == Transfer.Status.COMPLETED
    if completed != (status in COMPLETED_CODES):
        return Outcome.FLAGGED, "contradicts_final_status"
    if not completed:
        # A second rejection: its reason must sit on the same side of "system failure" as the stored one,
        # or the fee decision already made would be wrong. Staff decide; nothing is paid or taken again.
        was_system = transfer.rejection_cause == Transfer.Cause.SYSTEM
        if was_system != (reasons.classify(reason_code) == Transfer.Cause.SYSTEM):
            return Outcome.FLAGGED, "reason_conflict"
    return Outcome.NO_EFFECT, None


def _reject(transfer: Transfer, account: Account, reason_code: str, now: datetime) -> None:
    # Credited even if the account was frozen since: it is the customer's money coming back.
    account.balance += transfer.amount
    account.save(update_fields=["balance"])
    transfer.refund = Transaction.objects.create(
        account=account,
        direction=Transaction.Direction.CREDIT,
        category=Transaction.Category.REFUND,
        amount=transfer.amount,
        balance_after=account.balance,
        description=f"Refund: payment to {transfer.creditor_name} not accepted",
        counterparty=transfer.creditor_name,
        reference=f"{transfer.reference}R",  # unique: a second refund can't be saved
        created_at=now,
    )
    transfer.status = Transfer.Status.REJECTED
    transfer.reason_code = reason_code
    transfer.rejection_cause = reasons.classify(reason_code)
    transfer.status_changed_at = now
    if transfer.rejection_cause == Transfer.Cause.SYSTEM and transfer.fee > 0:
        # A system failure isn't the customer's fault: the fee comes back too, as its own line after the
        # amount. Any other cause keeps it (approved 2026-12-03, Q2); a payment from before fees has none.
        account.balance += transfer.fee
        account.save(update_fields=["balance"])
        transfer.fee_refund = Transaction.objects.create(
            account=account,
            direction=Transaction.Direction.CREDIT,
            category=Transaction.Category.REFUND,
            amount=transfer.fee,
            balance_after=account.balance,
            description=f"Refund: transfer fee {transfer.reference}",
            counterparty="NovaBank",
            reference=f"{transfer.reference}FR",
            created_at=now,
        )
    transfer.save(
        update_fields=[
            "refund",
            "fee_refund",
            "status",
            "reason_code",
            "rejection_cause",
            "status_changed_at",
        ]
    )


def _store(xml, digest, report, transfer, outcome, detail, received_by, now) -> NetworkMessage:
    return NetworkMessage.objects.create(
        direction=NetworkMessage.Direction.IN,
        kind=NetworkMessage.Kind.PACS002,
        msg_id=report.msg_id,
        body=xml,
        sha256=digest,
        transfer=transfer,
        tx_status=report.tx_status,
        reason_code=report.reason_code,
        outcome=outcome,
        detail=detail,
        received_by=received_by,
        created_at=now,
    )


def refuse_unread(code: str, detail: str, received_by: str, now: datetime) -> Result:
    """Refused before its body was read (too large): kept for staff without the body."""
    _refuse(b"", b"", code, detail, received_by, now)
    return Result("refused", code, detail=detail)


def _refuse(kept: bytes, xml, code: str, detail: str, received_by: str, now: datetime, report=None) -> None:
    """A message that can't be trusted is still kept for staff, linked to nothing."""
    raw = xml if isinstance(xml, bytes) else str(xml).encode("utf-8", "replace")
    NetworkMessage.objects.create(
        direction=NetworkMessage.Direction.IN,
        kind=NetworkMessage.Kind.PACS002,
        msg_id=report.msg_id if report else "",  # known when the message was valid but matched nothing
        body=kept,
        sha256=hashlib.sha256(raw).hexdigest(),
        tx_status=report.tx_status if report else "",
        reason_code=report.reason_code if report else "",
        outcome=Outcome.REFUSED,
        detail=f"{code}: {detail}"[:2000],
        received_by=received_by,
        created_at=now,
    )
    logger.warning("pacs.002 refused (%s), received by %s", code, received_by)
