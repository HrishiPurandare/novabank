"""What staff review (F3). Everything here is read-only: looking at a payment never moves money, and money
only moves through the services and `receive_pacs002`, where the rules and locks are."""

from django.contrib import admin
from django.db.models import Q
from django.utils import timezone

from payments import rules
from payments.models import NetworkMessage, Transfer


class ReadOnly(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class NeedsReview(admin.SimpleListFilter):
    title = "needs review"
    parameter_name = "review"

    def lookups(self, request, model_admin):
        return [("yes", "Flagged or refused")]

    def queryset(self, request, queryset):
        if self.value() == "yes":
            return queryset.filter(
                outcome__in=[NetworkMessage.Outcome.FLAGGED, NetworkMessage.Outcome.REFUSED]
            )
        return queryset


class Late(admin.SimpleListFilter):
    """Still on its way after its settlement date, in Dubai: the same rule as the customer's label."""

    title = "late"
    parameter_name = "late"

    def lookups(self, request, model_admin):
        return [("yes", "Late")]

    def queryset(self, request, queryset):
        if self.value() == "yes":
            today = timezone.now().astimezone(rules.DUBAI).date()
            return queryset.filter(Q(kind="LOCAL", status="PENDING", settlement_date__lt=today))
        return queryset


@admin.register(Transfer)
class TransferAdmin(ReadOnly):
    list_display = [
        "reference", "owner", "kind", "status", "amount", "fee", "settlement_date", "reason_code",
        "rejection_cause", "created_at",
    ]  # fmt: skip
    list_filter = [Late, "status", "kind", "rejection_cause"]
    search_fields = ["reference", "uetr", "creditor_name", "owner__email"]


@admin.register(NetworkMessage)
class NetworkMessageAdmin(ReadOnly):
    list_display = [
        "created_at",
        "direction",
        "kind",
        "msg_id",
        "tx_status",
        "reason_code",
        "outcome",
        "detail",
    ]
    list_filter = [NeedsReview, "outcome", "direction", "kind"]
    search_fields = ["msg_id", "transfer__reference"]
    exclude = ["body"]  # bytes; read through the payment's pacs.008 endpoint or the database
