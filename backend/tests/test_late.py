"""F3: a payment still on its way after its settlement date is late. A label, never a refund (BR-301, 302)."""

from datetime import date, datetime
from types import SimpleNamespace

import pytest

from payments import rules
from payments.iso20022 import settlement_date
from payments.rules import DUBAI
from tests.test_fees import ids, network, pay
from tests.test_result_emails import answer, everyday, payee  # noqa: F401 - fixtures


def payment(settles: date, status="PENDING", kind="LOCAL"):
    return SimpleNamespace(kind=kind, status=status, settlement_date=settles)


def dubai(*args) -> datetime:
    return datetime(*args, tzinfo=DUBAI)


def test_the_edge_is_midnight_in_dubai_after_the_settlement_date():
    p = payment(date(2026, 12, 7))
    assert not rules.is_late(p, dubai(2026, 12, 7, 23, 59, 59))
    assert rules.is_late(p, dubai(2026, 12, 8, 0, 0, 0))


def test_midnight_in_utc_is_not_midnight_in_dubai():
    p = payment(date(2026, 12, 7))
    assert not rules.is_late(p, datetime.fromisoformat("2026-12-07T19:59:59+00:00"))  # 23:59:59 Dubai
    assert rules.is_late(p, datetime.fromisoformat("2026-12-07T20:00:00+00:00"))


def test_a_friday_afternoon_payment_is_not_late_over_the_weekend():
    settles = settlement_date(dubai(2026, 12, 11, 14, 0))
    assert settles == date(2026, 12, 14)
    assert not rules.is_late(payment(settles), dubai(2026, 12, 14, 23, 59, 59))
    assert rules.is_late(payment(settles), dubai(2026, 12, 15, 0, 0))


@pytest.mark.parametrize(
    "p",
    [
        payment(date(2026, 12, 1), status="COMPLETED"),
        payment(date(2026, 12, 1), status="REJECTED"),
        payment(None, kind="OWN", status="COMPLETED"),
        payment(None, kind="LOCAL"),  # no settlement date: never guessed
    ],
)
def test_only_a_pending_payment_to_another_bank_can_be_late(p):
    assert not rules.is_late(p, dubai(2027, 1, 1))


def test_the_api_says_is_late_and_a_silent_bank_refunds_nothing(auth_api, user, everyday, payee):  # noqa: F811
    transfer = pay(user, everyday, payee)
    type(transfer).objects.filter(pk=transfer.pk).update(settlement_date=date(2026, 1, 1))
    body = auth_api.get(f"/api/transfers/{transfer.id}/").json()
    assert body["status"] == "PENDING" and body["is_late"] is True
    everyday.refresh_from_db()
    assert everyday.balance == 898  # 1000 - 100 - the 2.00 fee: nothing came back by time alone


def test_an_answer_naming_another_original_message_is_refused_and_it_stays_late(user, everyday, payee):  # noqa: F811
    from payments.iso20022 import build_pacs002
    from payments.models import Transfer

    transfer = pay(user, everyday, payee)
    Transfer.objects.filter(pk=transfer.pk).update(settlement_date=date(2026, 1, 1))
    xml = build_pacs002(transfer, msg_id=f"OTHR-{next(ids)}", created_at=transfer.created_at, status="ACSC")
    xml = xml.replace(f"MSG-{transfer.reference}".encode(), b"ENQ-SOMETHING-ELSE")  # an enquiry's MsgId
    result = network.receive_pacs002(xml, received_by="test", now=transfer.created_at)
    transfer.refresh_from_db()
    assert result.outcome == "refused" and transfer.status == "PENDING"
    assert rules.is_late(transfer, dubai(2026, 12, 10))
