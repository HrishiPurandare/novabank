"""Payments made before 1.3.0: store the settlement date their pacs.008 already carried, and start
status_changed_at at the moment they were made (nothing has changed their status since)."""

from datetime import time, timedelta
from zoneinfo import ZoneInfo

from django.db import migrations
from django.db.models import F

DUBAI = ZoneInfo("Asia/Dubai")


def _settlement_date(created_at):
    # A frozen copy of payments.iso20022.settlement_date as it was in 1.2.3: a migration must give the
    # same result even after that function changes.
    local = created_at.astimezone(DUBAI)
    day = local.date()
    if day.weekday() not in {5, 6} and local.time() < time(14, 0):
        return day
    day += timedelta(days=1)
    while day.weekday() in {5, 6}:
        day += timedelta(days=1)
    return day


def forwards(apps, schema_editor):
    Transfer = apps.get_model("payments", "Transfer")
    Transfer.objects.update(status_changed_at=F("created_at"))
    pending = Transfer.objects.filter(kind="LOCAL", settlement_date__isnull=True).only("created_at")
    batch = []
    for transfer in pending.iterator(chunk_size=2000):
        transfer.settlement_date = _settlement_date(transfer.created_at)
        batch.append(transfer)
    Transfer.objects.bulk_update(batch, ["settlement_date"], batch_size=2000)


class Migration(migrations.Migration):
    dependencies = [("payments", "0004_network_messages_and_rejections")]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
