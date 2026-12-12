import uuid

from django.conf import settings
from django.db import models
from django.db.models.functions import Now
from django.utils import timezone

from banking.models import Account, Transaction
from core.text import validate_single_line


class Beneficiary(models.Model):
    """Someone the customer can send money to. Usable only after OTP confirmation."""

    class Status(models.TextChoices):
        PENDING = "PENDING"  # waiting for the OTP
        ACTIVE = "ACTIVE"
        LOCKED = "LOCKED"  # too many wrong OTPs: delete and add again

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="beneficiaries"
    )
    name = models.CharField(max_length=140, validators=[validate_single_line])
    iban = models.CharField(max_length=23)
    nickname = models.CharField(max_length=40, blank=True, validators=[validate_single_line])
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    created_at = models.DateTimeField(default=timezone.now)
    activated_at = models.DateTimeField(
        null=True, blank=True
    )  # the 24-hour new-beneficiary limit starts here
    otp_hash = models.CharField(max_length=64, blank=True)
    otp_expires_at = models.DateTimeField(null=True, blank=True)
    otp_attempts = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            models.UniqueConstraint(fields=["owner", "iban"], name="unique_beneficiary_per_customer")
        ]

    def __str__(self) -> str:
        return f"{self.name} {self.iban}"


class Transfer(models.Model):
    class Kind(models.TextChoices):
        OWN = "OWN"  # between the customer's own accounts
        INTERNAL = "INTERNAL"  # to another NovaBank customer: instant
        LOCAL = "LOCAL"  # to another UAE bank: sent as an ISO 20022 pacs.008 message

    class Status(models.TextChoices):
        COMPLETED = "COMPLETED"
        PENDING = "PENDING"  # handed to the payment network, not yet settled
        REJECTED = "REJECTED"  # the other bank said no: the money is back (pacs.002 RJCT)

    class Cause(models.TextChoices):
        """Why a payment was rejected, decided once from the reason code when the rejection arrives."""

        SYSTEM = "SYSTEM"  # a technical failure: not the customer's fault
        OTHER = "OTHER"  # the account or bank given can't take the payment
        UNCLASSIFIED = "UNCLASSIFIED"  # a code NovaBank doesn't know: staff review it

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="transfers")
    reference = models.CharField(max_length=20, unique=True)
    # Unique end-to-end transaction reference: follows the payment through every bank (pacs.008 <UETR>).
    uetr = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    kind = models.CharField(max_length=10, choices=Kind.choices)
    status = models.CharField(max_length=10, choices=Status.choices)
    from_account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="outgoing_transfers")
    to_account = models.ForeignKey(
        Account, on_delete=models.PROTECT, null=True, blank=True, related_name="incoming_transfers"
    )
    beneficiary = models.ForeignKey(Beneficiary, on_delete=models.SET_NULL, null=True, blank=True)
    creditor_name = models.CharField(max_length=150)  # own-account transfers store the customer's name (150)
    creditor_iban = models.CharField(max_length=23)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=3, default="AED")
    remarks = models.CharField(max_length=140, blank=True)
    idempotency_key = models.CharField(max_length=64)
    request_fingerprint = models.CharField(max_length=64)  # hash of the request body, to spot key reuse
    debit = models.OneToOneField(Transaction, on_delete=models.PROTECT, related_name="+")
    credit = models.OneToOneField(
        Transaction, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    # Payments to other banks only: the day it should arrive, fixed when it is sent (pacs.008 IntrBkSttlmDt).
    settlement_date = models.DateField(null=True, blank=True)
    status_changed_at = models.DateTimeField(default=timezone.now, db_default=Now())
    # db_default: rows written by code that doesn't know these columns yet still get "".
    reason_code = models.CharField(max_length=4, blank=True, default="", db_default="")  # pacs.002 Rsn/Cd
    rejection_cause = models.CharField(
        max_length=12, choices=Cause.choices, blank=True, default="", db_default=""
    )
    refund = models.OneToOneField(
        Transaction, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    # The fee charged with this payment: 0.00 when free, and for payments made before fees (db_default).
    fee = models.DecimalField(max_digits=14, decimal_places=2, default=0, db_default=0)
    fee_debit = models.OneToOneField(
        Transaction, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    # Only when a system failure stopped the payment (the stored cause), decided with the rejection.
    fee_refund = models.OneToOneField(
        Transaction, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "idempotency_key"], name="unique_idempotency_key_per_customer"
            ),
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="transfer_amount_positive"),
            models.CheckConstraint(
                condition=models.Q(status__in=["COMPLETED", "PENDING", "REJECTED"]),
                name="transfer_status_known",
            ),
            # A rejected payment always has its refund line and its cause, and only a rejected one does.
            # Only a payment to another bank can be rejected, and its refund is a line of its own.
            models.CheckConstraint(
                condition=models.Q(
                    status="REJECTED",
                    kind="LOCAL",
                    refund__isnull=False,
                    rejection_cause__in=["SYSTEM", "OTHER", "UNCLASSIFIED"],
                )
                | (~models.Q(status="REJECTED") & models.Q(refund__isnull=True, rejection_cause="")),
                name="rejected_if_and_only_if_refunded",
            ),
            models.CheckConstraint(
                condition=~models.Q(refund=models.F("debit")) & ~models.Q(refund=models.F("credit")),
                name="refund_is_its_own_line",
            ),
            # F4. Stored values only, never a reason code: the code table can change without a migration.
            models.CheckConstraint(
                condition=models.Q(fee__gt=0, fee_debit__isnull=False)
                | models.Q(fee=0, fee_debit__isnull=True),
                name="fee_charged_if_and_only_if_fee_line",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    status="REJECTED", rejection_cause="SYSTEM", fee__gt=0, fee_refund__isnull=False
                )
                | (
                    ~models.Q(status="REJECTED", rejection_cause="SYSTEM", fee__gt=0)
                    & models.Q(fee_refund__isnull=True)
                ),
                name="fee_back_if_and_only_if_system_failure",
            ),
            models.CheckConstraint(
                condition=~models.Q(fee_debit=models.F("debit"))
                & ~models.Q(fee_debit=models.F("credit"))
                & ~models.Q(fee_refund=models.F("debit"))
                & ~models.Q(fee_refund=models.F("credit"))
                & ~models.Q(fee_refund=models.F("refund"))
                & ~models.Q(fee_refund=models.F("fee_debit"))
                & ~models.Q(fee_debit=models.F("refund")),
                name="fee_lines_are_their_own",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.reference} {self.amount} {self.currency}"


class NetworkMessage(models.Model):
    """Every ISO 20022 message exchanged with another bank, stored as the exact bytes sent or received."""

    class Direction(models.TextChoices):
        OUT = "OUT"  # sent by NovaBank
        IN = "IN"  # received from another bank

    class Kind(models.TextChoices):
        PACS008 = "pacs.008"  # the payment
        PACS002 = "pacs.002"  # the other bank's status answer

    class Outcome(models.TextChoices):
        SENT = "SENT"
        APPLIED = "APPLIED"  # changed the payment's status
        NOTED = "NOTED"  # an interim status: recorded, nothing changes
        NO_EFFECT = "NO_EFFECT"  # the payment already had this final result
        FLAGGED = "FLAGGED"  # contradicts what is known: staff review it
        REFUSED = "REFUSED"  # invalid or for no known payment: kept for review only

    direction = models.CharField(max_length=3, choices=Direction.choices)
    kind = models.CharField(max_length=8, choices=Kind.choices)
    msg_id = models.CharField(max_length=35)  # GrpHdr/MsgId
    body = models.BinaryField()  # bytes, not text: Postgres text can't hold a NUL a bad message may carry
    sha256 = models.CharField(max_length=64)
    transfer = models.ForeignKey(
        Transfer, on_delete=models.PROTECT, null=True, blank=True, related_name="network_messages"
    )
    tx_status = models.CharField(max_length=4, blank=True)  # pacs.002 TxSts
    reason_code = models.CharField(max_length=4, blank=True)  # pacs.002 StsRsnInf/Rsn/Cd
    outcome = models.CharField(max_length=10, choices=Outcome.choices)
    detail = models.TextField(blank=True)  # why it was refused or flagged
    received_by = models.CharField(max_length=254, blank=True)  # operator email, or "command:<os user>"
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]
        permissions = [("deliver_pacs002", "Can deliver another bank's pacs.002 answer")]
        constraints = [
            # A message id is used once per direction; a refused message never blocks its corrected copy.
            models.UniqueConstraint(
                fields=["direction", "msg_id"],
                condition=~models.Q(outcome="REFUSED"),
                name="unique_msg_id_per_direction",
            )
        ]

    def __str__(self) -> str:
        return f"{self.direction} {self.kind} {self.msg_id}"


class LimitChange(models.Model):
    """A customer's request to change their daily limit (F5). Never deleted: only state and times move.

    The limit in force is worked out from these rows and the time (`rules.daily_limit`), so nothing has
    to run at the moment a raise starts. What the customer sees (SCHEDULED, ACTIVE, EXPIRED) follows from
    `state` and the times; see `status_at`.
    """

    class Kind(models.TextChoices):
        RAISE = "RAISE"  # starts 12 h after its code is confirmed
        LOWER = "LOWER"  # applies the moment its code is confirmed

    class State(models.TextChoices):
        WAITING_FOR_CODE = "WAITING_FOR_CODE"
        CONFIRMED = "CONFIRMED"
        CANCELLED = "CANCELLED"  # wrong codes, outdated, cancelled by the customer, or lowered over
        REPLACED = "REPLACED"  # a later raise was confirmed before this one started

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="limit_changes"
    )
    kind = models.CharField(max_length=5, choices=Kind.choices)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    state = models.CharField(max_length=16, choices=State.choices, default=State.WAITING_FOR_CODE)
    created_at = models.DateTimeField()
    confirmed_at = models.DateTimeField(null=True, blank=True)
    effective_at = models.DateTimeField(null=True, blank=True)  # when the new limit starts
    ended_at = models.DateTimeField(null=True, blank=True)  # cancelled or replaced at
    otp_hash = models.CharField(max_length=64)
    otp_expires_at = models.DateTimeField()
    otp_attempts = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount__gte=0, amount__lte=250000), name="limit_change_amount_in_range"
            ),
            models.CheckConstraint(
                condition=~models.Q(state="CONFIRMED")
                | models.Q(confirmed_at__isnull=False, effective_at__isnull=False),
                name="confirmed_limit_change_has_its_times",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.kind} to {self.amount} ({self.state})"

    def status_at(self, now) -> str:
        if self.state == self.State.WAITING_FOR_CODE:
            return "EXPIRED" if now > self.otp_expires_at else "WAITING_FOR_CODE"
        if self.state == self.State.CONFIRMED:
            return "SCHEDULED" if self.effective_at > now else "ACTIVE"
        return self.state
