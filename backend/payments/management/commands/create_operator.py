import os

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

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
        existing = users.filter(email=EMAIL).first()
        if existing and not existing.is_staff:
            raise CommandError(f"{EMAIL} is a customer, not the operator. Nothing changed.")

        if not password:
            # Never a published default: the demo customers' password is in the README, and a known operator
            # password would let a customer reject their own payment and take the refund.
            if existing and existing.is_active:
                existing.is_active = False
                existing.save(update_fields=["is_active"])
                self.stdout.write("NOVABANK_OPERATOR_PASSWORD is empty: the operator is switched off.")
            else:
                self.stdout.write("NOVABANK_OPERATOR_PASSWORD is empty: no operator.")
            return

        operator = existing or users.model(email=EMAIL, full_name="NovaBank Operations")
        try:
            validate_password(password, operator)
        except ValidationError as error:
            raise CommandError("Operator password refused: " + " ".join(error.messages)) from error
        operator.is_staff, operator.is_superuser, operator.is_active = True, False, True
        operator.set_password(password)
        operator.save()
        operator.groups.clear()
        operator.user_permissions.set(
            Permission.objects.filter(content_type__app_label="payments", codename__in=PERMISSIONS)
        )
        self.stdout.write(f"Operator {EMAIL} is ready.")
