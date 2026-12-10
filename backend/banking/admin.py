from django.contrib import admin

from banking.models import Account, Transaction


@admin.register(Account)
class AccountAdmin(admin.ModelAdmin):
    list_display = ["iban", "owner", "type", "balance", "status"]
    list_filter = ["type", "status"]
    search_fields = ["iban", "owner__email"]
    # Money moves only through statement lines; an edited balance would disagree with its own statement.
    # The owner too: moving an account to someone else moves its money outside the ledger.
    readonly_fields = ["iban", "balance", "owner", "currency"]

    def has_add_permission(self, request):
        return False  # accounts are opened by the bank's code (seed, registration), never by hand


@admin.register(Transaction)
class TransactionAdmin(admin.ModelAdmin):
    list_display = ["reference", "account", "direction", "category", "amount", "created_at"]
    list_filter = ["direction", "category"]
    search_fields = ["reference", "description", "counterparty"]

    # Statement lines are never edited: a correction is a new line (models.py).
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
