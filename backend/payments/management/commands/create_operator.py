import os

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken

EMAIL = "operator@novabank.example"
# Deliver the other bank's answers and look at payments and messages: nothing else, never a superuser.
PERMISSIONS = ["deliver_pacs002", "view_transfer", "view_networkmessage"]


class Command(BaseCommand):
    help = (
        "Create or update the operator who may deliver pacs.002 answers, from NOVABANK_OPERATOR_PASSWORD. "
        "Without a password there is no operator, and an existing one is switched off."
    )

    def handle(self, *args, **options):
        password = os.getenv("NOVABANK_OPERATOR_PASSWORD", "")
        users = get_user_model().objects
        existing = users.filter(email__iexact=EMAIL).first()
        if existing and not existing.user_permissions.filter(codename="deliver_pacs002").exists():
            # A customer (or an admin) at this address: never promote or demote them, and never stop the API
            # from starting over it (the entrypoint runs this before the server). The endpoint stays closed.
            self.stderr.write(
                f"{EMAIL} belongs to an account that isn't the operator. No operator; nothing changed."
            )
            return

        if not password:
            # Never a published default: the demo customers' password is in the README, and a known operator
            # password would let a customer reject their own payment and take the refund.
            if existing and existing.is_active:
                existing.is_active = False
                existing.save(update_fields=["is_active"])
                _end_sessions(existing)
                self.stdout.write("NOVABANK_OPERATOR_PASSWORD is empty: the operator is switched off.")
            else:
                self.stdout.write("NOVABANK_OPERATOR_PASSWORD is empty: no operator.")
            return

        operator = existing or users.model(email=EMAIL, full_name="NovaBank Operations")
        try:
            validate_password(password, operator)
        except ValidationError as error:
            raise CommandError("Operator password refused: " + " ".join(error.messages)) from error
        # A new password, or switched on again: sessions from before must not come back.
        fresh_start = bool(existing) and (not existing.is_active or not existing.check_password(password))
        # Not staff: the endpoint checks the permission only, and the admin login has no rate limit.
        operator.is_staff, operator.is_superuser, operator.is_active = False, False, True
        operator.set_password(password)
        operator.save()
        if fresh_start:
            _end_sessions(operator)
        operator.groups.clear()
        operator.user_permissions.set(
            Permission.objects.filter(content_type__app_label="payments", codename__in=PERMISSIONS)
        )
        self.stdout.write(f"Operator {EMAIL} is ready.")


def _end_sessions(user) -> None:
    """Every refresh token the user holds is blacklisted. Access tokens made with an old password die with it
    (CHECK_REVOKE_TOKEN); one made with the same password lives out its 15 minutes."""
    for token in OutstandingToken.objects.filter(user=user):
        BlacklistedToken.objects.get_or_create(token=token)
