"""python manage.py reconcile [--date YYYY-MM-DD]: yesterday in Dubai by default. Exit code 1 on a difference.

Read-only. A nightly schedule is a real bank's job; here it runs when someone runs it.
"""

import sys
from datetime import date, timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from payments.reconciliation import aed, reconcile
from payments.rules import DUBAI


class Command(BaseCommand):
    help = "Check that the payments, statement lines and messages of one Dubai day agree."

    def add_arguments(self, parser):
        parser.add_argument(
            "--date", type=date.fromisoformat, help="Dubai day, YYYY-MM-DD (default yesterday)"
        )

    def handle(self, *args, **options):
        day = options["date"] or timezone.now().astimezone(DUBAI).date() - timedelta(days=1)
        report = reconcile(day)
        self.stdout.write(f"Reconciliation for {day.isoformat()} (Dubai)")
        self.stdout.write(
            f"  {report.payments} payments to other banks made or finalised, {aed(report.paid)}"
        )
        self.stdout.write(f"  refund lines: {report.refund_lines}, {aed(report.refunded)}")
        if not report.differences:
            self.stdout.write("No differences.")
            return
        self.stdout.write(f"{len(report.differences)} differences:")
        for difference in report.differences:
            self.stdout.write(f"  {difference}")
        sys.exit(1)
