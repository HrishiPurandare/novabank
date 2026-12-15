"""Race conditions: many requests at the same moment. Postgres only, because SQLite ignores row locks.

These run in CI's Postgres job. Each thread gets its own database connection, like separate web workers.
"""

import threading
from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import connection, connections
from django.utils import timezone

from banking.models import Transaction
from payments import network, services
from payments.errors import TransferRejected
from payments.iso20022 import build_pacs002
from payments.models import Beneficiary, NetworkMessage, Transfer

pytestmark = [
    pytest.mark.django_db(transaction=True),  # real commits, so other connections can see them
    pytest.mark.skipif(connection.vendor != "postgresql", reason="needs real row locks (Postgres)"),
]


def run_together(calls):
    """Start every call at the same instant; return each one's result or error code."""
    barrier = threading.Barrier(len(calls))
    results = [None] * len(calls)

    def worker(i, call):
        try:
            barrier.wait()
            results[i] = ("ok", call())
        except TransferRejected as exc:
            results[i] = ("rejected", exc.detail["code"])
        finally:
            connections.close_all()  # each thread's own connection

    threads = [threading.Thread(target=worker, args=(i, c)) for i, c in enumerate(calls)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


def transfer(user, key, **data):
    return lambda: services.create_transfer(user, data, idempotency_key=key, now=timezone.now())


def test_ten_simultaneous_withdrawals_never_overdraw(user, make_account):
    source = make_account(user, balance="5000.00")
    target = make_account(user, balance="0.00")
    calls = [
        transfer(user, f"k{i}", from_account=source.id, to_account=target.id, amount=Decimal("1000.00"))
        for i in range(10)
    ]
    results = run_together(calls)
    assert sum(r[0] == "ok" for r in results) == 5
    assert sorted(r[1] for r in results if r[0] == "rejected") == ["insufficient_funds"] * 5
    source.refresh_from_db()
    target.refresh_from_db()
    assert source.balance == Decimal("0.00") and target.balance == Decimal("5000.00")


def test_two_accounts_cannot_both_slip_under_the_daily_limit(user, make_account):
    first, second = make_account(user, balance="40000.00"), make_account(user, balance="40000.00")
    payee = Beneficiary.objects.create(
        owner=user,
        name="Rohit Patil",
        iban="AE070331234567890123456",
        status="ACTIVE",
        activated_at=timezone.now() - timedelta(days=3),
    )
    results = run_together(
        [
            transfer(user, "a", from_account=first.id, beneficiary=payee.id, amount=Decimal("30000.00")),
            transfer(user, "b", from_account=second.id, beneficiary=payee.id, amount=Decimal("30000.00")),
        ]
    )
    # Without the per-customer lock both would see "AED 0 sent today" and pass: AED 60,000 in one day.
    assert sorted(r[0] for r in results) == ["ok", "rejected"]
    assert [r[1] for r in results if r[0] == "rejected"] == ["daily_limit_exceeded"]


def test_the_same_request_sent_five_times_at_once_pays_once(user, make_account):
    source = make_account(user, balance="1000.00")
    target = make_account(user, balance="0.00")
    calls = [
        transfer(user, "double-click", from_account=source.id, to_account=target.id, amount=Decimal("100.00"))
        for _ in range(5)
    ]
    results = run_together(calls)
    assert all(r[0] == "ok" for r in results)
    assert len({r[1][0].pk for r in results}) == 1  # everyone got the same transfer back
    assert Transfer.objects.count() == 1
    source.refresh_from_db()
    assert source.balance == Decimal("900.00")


# ---------- the other bank's answer (F2c) ----------


@pytest.fixture
def sent(user, make_account):
    """A payment of AED 250.00 to another bank; the account keeps AED 748.00 after the AED 2.00 fee.

    The rejections below use AC04 (payee's side): the amount comes back, the fee doesn't."""
    account = make_account(user, balance="1000.00")
    payee = Beneficiary.objects.create(
        owner=user, name="Rohit Patil", iban="AE070331234567890123456", status="ACTIVE",
        activated_at=timezone.now() - timedelta(days=3),
    )  # fmt: skip
    data = {"from_account": account.id, "beneficiary": payee.id, "amount": Decimal("250.00")}
    payment, _ = services.create_transfer(user, data, idempotency_key="sent", now=timezone.now())
    return payment, account, payee


def receive(xml):
    return lambda: network.receive_pacs002(xml, received_by="test", now=timezone.now())


def answer(payment, status, reason="", msg_id=None):
    msg_id = msg_id or f"OTHR-{status}-{reason}"
    return build_pacs002(payment, msg_id=msg_id, created_at=timezone.now(), status=status, reason=reason)


def test_the_same_rejection_delivered_five_times_at_once_refunds_once(sent):
    payment, account, _ = sent
    results = run_together([receive(answer(payment, "RJCT", "AC04")) for _ in range(5)])
    assert sorted(r[1].outcome for r in results) == ["applied"] + ["duplicate"] * 4
    account.refresh_from_db()
    # AC04 is the payee's side: the amount comes back, the AED 2.00 fee stays (F4).
    assert account.balance == Decimal("998.00") and Transaction.objects.filter(category="REFUND").count() == 1
    assert NetworkMessage.objects.filter(direction="IN").count() == 1


def test_the_same_system_failure_five_times_at_once_gives_the_fee_back_once(sent, mailoutbox):
    payment, account, _ = sent
    run_together([receive(answer(payment, "RJCT", "AB08")) for _ in range(5)])
    account.refresh_from_db()
    assert account.balance == Decimal("1000.00")
    assert sorted(Transaction.objects.filter(category="REFUND").values_list("amount", flat=True)) == [
        Decimal("2.00"),
        Decimal("250.00"),
    ]
    assert [m.subject for m in mailoutbox] == ["NovaBank: your payment wasn't accepted"]  # one email


def test_accepted_and_rejected_at_once_exactly_one_wins(sent):
    payment, account, _ = sent
    results = run_together([receive(answer(payment, "ACSC")), receive(answer(payment, "RJCT", "AC04"))])
    assert sorted(r[1].outcome for r in results) == ["applied", "flagged"]
    payment.refresh_from_db()
    account.refresh_from_db()
    refunded = Transaction.objects.filter(category="REFUND").count()
    assert (payment.status, refunded, account.balance) in [
        ("COMPLETED", 0, Decimal("748.00")),
        ("REJECTED", 1, Decimal("998.00")),
    ]


def test_a_rejection_during_a_payment_from_the_same_account_never_deadlocks(sent, user):
    payment, account, payee = sent
    data = {"from_account": account.id, "beneficiary": payee.id, "amount": Decimal("700.00")}
    results = run_together(
        [
            receive(answer(payment, "RJCT", "AC04")),
            lambda: services.create_transfer(user, data, idempotency_key="during", now=timezone.now()),
        ]
    )
    assert all(r is not None and r[0] == "ok" for r in results), results  # a deadlock would leave None
    account.refresh_from_db()
    # Either order: 748.00 + 250.00 back - 700.00 - its 2.00 fee.
    assert account.balance == Decimal("296.00")


def test_a_rejection_during_an_incoming_payment_never_deadlocks(sent, make_user, make_account):
    payment, account, _ = sent
    aniket = make_user(email="aniket@example.com")
    omars = make_account(aniket, balance="500.00")
    to_priya = Beneficiary.objects.create(
        owner=aniket, name="Priya Deshpande", iban=account.iban, status="ACTIVE",
        activated_at=timezone.now() - timedelta(days=3),
    )  # fmt: skip
    data = {"from_account": omars.id, "beneficiary": to_priya.id, "amount": Decimal("100.00")}
    results = run_together(
        [
            receive(answer(payment, "RJCT", "AC04")),
            lambda: services.create_transfer(aniket, data, idempotency_key="in", now=timezone.now()),
        ]
    )
    assert all(r is not None and r[0] == "ok" for r in results), results
    account.refresh_from_db()
    assert account.balance == Decimal("748.00") + Decimal("250.00") + Decimal("100.00")


# ---------- OTP guesses and limit changes (F5a) ----------


class CountChecks:
    """Wraps otp.matches to count how many codes were really compared."""

    def __init__(self, monkeypatch):
        from payments import otp

        self.calls = 0
        self.lock = threading.Lock()
        real = otp.matches

        def counting(*args, **kwargs):
            with self.lock:
                self.calls += 1
            return real(*args, **kwargs)

        monkeypatch.setattr(otp, "matches", counting)


def a_wrong_code(right: str) -> str:
    return "000000" if right != "000000" else "111111"


def test_five_wrong_limit_codes_at_once_are_checked_at_most_three_times(user, mailoutbox, monkeypatch):
    import re

    from payments import limits
    from payments.models import LimitChange

    change = limits.request_change(user, Decimal("10000"), timezone.now())
    wrong = a_wrong_code(re.search(r"is (\d{6})", mailoutbox[-1].body).group(1))
    checks = CountChecks(monkeypatch)
    results = run_together(
        [lambda: limits.confirm_change(user, change.pk, wrong, timezone.now()) for _ in range(5)]
    )
    assert checks.calls == 3
    assert sorted(r[1] for r in results) == ["otp_invalid", "otp_invalid"] + ["otp_locked"] * 3
    change.refresh_from_db()
    assert change.state == LimitChange.State.CANCELLED and change.otp_attempts == 3


def test_five_wrong_payee_codes_at_once_are_checked_at_most_three_times(user, mailoutbox, monkeypatch):
    import re

    beneficiary = services.add_beneficiary(
        user, name="Rohit Patil", iban="AE070331234567890123456", nickname="", now=timezone.now()
    )
    wrong = a_wrong_code(re.search(r"is (\d{6})", mailoutbox[-1].body).group(1))
    checks = CountChecks(monkeypatch)
    results = run_together(
        [lambda: services.confirm_beneficiary(beneficiary, wrong, timezone.now()) for _ in range(5)]
    )
    assert checks.calls == 3
    assert sorted(r[1] for r in results) == ["otp_invalid", "otp_invalid"] + ["otp_locked"] * 3
    beneficiary.refresh_from_db()
    assert beneficiary.status == Beneficiary.Status.LOCKED and beneficiary.otp_attempts == 3


def test_a_lowering_confirmed_during_a_payment_uses_the_old_or_the_new_limit(user, make_account, mailoutbox):
    import re

    from payments import limits, rules

    account = make_account(user, balance="100000.00")
    payee = Beneficiary.objects.create(
        owner=user, name="Rohit Patil", iban="AE070331234567890123456", status="ACTIVE",
        activated_at=timezone.now() - timedelta(days=3),
    )  # fmt: skip
    change = limits.request_change(user, Decimal("10000"), timezone.now())
    code = re.search(r"is (\d{6})", mailoutbox[-1].body).group(1)
    results = run_together(
        [
            lambda: limits.confirm_change(user, change.pk, code, timezone.now()),
            transfer(
                user, "during", from_account=account.id, beneficiary=payee.id, amount=Decimal("30000.00")
            ),
        ]
    )
    assert results[0][0] == "ok", results  # the lowering always applies
    assert results[1] in [("ok", results[1][1]), ("rejected", "daily_limit_exceeded")], results
    assert rules.daily_limit(user, timezone.now()) == Decimal("10000.00")
