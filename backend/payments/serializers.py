from decimal import Decimal

from django.utils import timezone
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from banking.iban import format_iban
from core.text import validate_single_line
from payments import reasons, rules
from payments.models import Beneficiary, Transfer


class BeneficiarySerializer(serializers.ModelSerializer):
    # Longer than 23 on input: people paste IBANs with spaces ("AE07 0331 ..."). Stored without them.
    iban = serializers.CharField(max_length=34)
    iban_display = serializers.SerializerMethodField()
    # What a payment to this payee costs, for the review step. Reveals nothing: the bank code is in the IBAN.
    transfer_fee = serializers.SerializerMethodField()

    class Meta:
        model = Beneficiary
        fields = [
            "id", "name", "iban", "iban_display", "nickname", "status", "created_at", "activated_at",
            "transfer_fee",
        ]  # fmt: skip
        read_only_fields = ["id", "status", "created_at", "activated_at"]

    def get_iban_display(self, beneficiary: Beneficiary) -> str:
        return format_iban(beneficiary.iban)

    @extend_schema_field(serializers.DecimalField(max_digits=14, decimal_places=2))
    def get_transfer_fee(self, beneficiary: Beneficiary) -> str:
        return f"{rules.transfer_fee(beneficiary.iban):.2f}"


class ConfirmSerializer(serializers.Serializer):
    otp = serializers.RegexField(r"^\d{6}$", error_messages={"invalid": "The code is 6 digits."})


class TransferRequestSerializer(serializers.Serializer):
    from_account = serializers.IntegerField()
    to_account = serializers.IntegerField(required=False, help_text="One of your own accounts")
    beneficiary = serializers.IntegerField(required=False, help_text="A confirmed beneficiary")
    amount = serializers.DecimalField(max_digits=14, decimal_places=2, min_value=Decimal("0.01"))
    remarks = serializers.CharField(
        max_length=140, required=False, allow_blank=True, validators=[validate_single_line]
    )

    def validate(self, attrs):
        if bool(attrs.get("to_account")) == bool(attrs.get("beneficiary")):
            raise serializers.ValidationError("Send to exactly one of: to_account, beneficiary.")
        return attrs


REJECTIONS = ["account_not_found", "account_closed", "account_blocked", "technical_problem", "not_accepted"]


class TransferSerializer(serializers.ModelSerializer):
    # Never the raw reason code or the cause: RR04 (compliance) must look like any other "not_accepted".
    rejection = serializers.SerializerMethodField()
    fee_refunded = serializers.SerializerMethodField()
    is_late = serializers.SerializerMethodField()

    def get_is_late(self, transfer) -> bool:
        return rules.is_late(transfer, timezone.now())

    @extend_schema_field(serializers.ChoiceField(choices=REJECTIONS, allow_null=True))
    def get_rejection(self, transfer) -> str | None:
        if transfer.status != Transfer.Status.REJECTED:
            return None
        return reasons.customer_reason(transfer.rejection_cause, transfer.reason_code)

    @extend_schema_field(serializers.BooleanField(allow_null=True))
    def get_fee_refunded(self, transfer) -> bool | None:
        """Null unless a payment with a fee was rejected. Never says why beyond "returned" or "kept"."""
        if transfer.status != Transfer.Status.REJECTED or transfer.fee == 0:
            return None
        return transfer.fee_refund_id is not None

    class Meta:
        model = Transfer
        fields = [
            "id",
            "reference",
            "uetr",
            "kind",
            "status",
            "from_account",
            "to_account",
            "beneficiary",
            "creditor_name",
            "creditor_iban",
            "amount",
            "currency",
            "remarks",
            "created_at",
            "settlement_date",
            "status_changed_at",
            "rejection",
            "fee",
            "fee_refunded",
            "is_late",
        ]
        read_only_fields = fields
