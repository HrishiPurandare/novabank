from decimal import Decimal

from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from banking.iban import format_iban
from core.text import validate_single_line
from payments import reasons
from payments.models import Beneficiary, Transfer


class BeneficiarySerializer(serializers.ModelSerializer):
    # Longer than 23 on input: people paste IBANs with spaces ("AE07 0331 ..."). Stored without them.
    iban = serializers.CharField(max_length=34)
    iban_display = serializers.SerializerMethodField()

    class Meta:
        model = Beneficiary
        fields = ["id", "name", "iban", "iban_display", "nickname", "status", "created_at", "activated_at"]
        read_only_fields = ["id", "status", "created_at", "activated_at"]

    def get_iban_display(self, beneficiary: Beneficiary) -> str:
        return format_iban(beneficiary.iban)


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

    @extend_schema_field(serializers.ChoiceField(choices=REJECTIONS, allow_null=True))
    def get_rejection(self, transfer) -> str | None:
        if transfer.status != Transfer.Status.REJECTED:
            return None
        return reasons.customer_reason(transfer.rejection_cause, transfer.reason_code)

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
        ]
        read_only_fields = fields
