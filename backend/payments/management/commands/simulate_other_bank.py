import getpass
import secrets

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from payments.iso20022 import DUBAI, build_pacs002
from payments.models import Transfer
from payments.network import receive_pacs002


class Command(BaseCommand):
    help = (
        "Answer a payment to another bank as that bank would, with a pacs.002 sent through the same door "
        "as a real one. Never runs by itself, so tests and demos stay repeatable."
    )

    def add_arguments(self, parser):
        parser.add_argument("reference", help="the payment's reference, e.g. TRF261208AB12CD34")
        parser.add_argument("--status", required=True, help="ACSC, ACCC, RJCT or an interim code")
        parser.add_argument("--reason", default="", help="reason code, needed with RJCT (e.g. AC04, AB08)")

    def handle(self, *args, **options):
        if not settings.NOVABANK["SIMULATOR"]:
            raise CommandError("The simulated bank is off here. Set NOVABANK_SIMULATOR=true to use it.")
        if options["status"] == "RJCT" and not options["reason"]:
            raise CommandError("A rejection needs a reason code: --reason AC04, for example.")
        transfer = Transfer.objects.filter(reference=options["reference"]).first()
        if transfer is None:
            raise CommandError(f"No payment with reference {options['reference']}.")
        now = timezone.now()
        xml = build_pacs002(
            transfer,
            msg_id=f"SIM-{secrets.token_hex(8).upper()}",
            created_at=now.astimezone(DUBAI),
            status=options["status"],
            reason=options["reason"],
        )
        result = receive_pacs002(xml, received_by=f"command:{getpass.getuser()}"[:254], now=now)
        transfer.refresh_from_db()
        detail = f" ({result.code})" if result.code else ""
        self.stdout.write(f"{transfer.reference}: {result.outcome}{detail}, payment is {transfer.status}")
