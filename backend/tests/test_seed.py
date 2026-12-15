"""The demo data is test data: it must be reproducible, internally consistent and never reach production."""

from datetime import date
from decimal import Decimal

import pytest
from django.core.management import CommandError, call_command
from django.db.models import Sum

from banking.iban import is_valid_uae_iban
from banking.models import Account, Transaction
from banking.seed import CUSTOMERS, DEMO_PASSWORD, reset, seed

TODAY = date(2026, 11, 22)


def snapshot():
    return sorted(
        (a.owner.email, a.iban, str(a.balance), a.transactions.count()) for a in Account.objects.all()
    )


def test_same_seed_same_data(db):
    seed(seed_value=7, today=TODAY)
    first = snapshot()
    reset()
    seed(seed_value=7, today=TODAY)
    assert snapshot() == first


def test_a_different_seed_gives_different_data(db):
    seed(seed_value=7, today=TODAY)
    first = snapshot()
    reset()
    seed(seed_value=8, today=TODAY)
    assert snapshot() != first


def identities():
    # In the order the app lists them (Account.Meta.ordering), not sorted: the order is part of the page.
    # opened_at's date is `today - 90 days`, so only its time of day is compared.
    return [(a.owner.email, a.nickname, a.iban, a.opened_at.time()) for a in Account.objects.all()]


def test_accounts_and_their_order_do_not_depend_on_the_day_the_data_is_seeded(db):
    # Statements are relative to "today", but who owns which account number must not be: screenshots,
    # visual baselines and test data that mention an IBAN would break every day. Found by the
    # Playwright visual tests: CI seeded on 2026-11-30 and a laptop seeded on 2026-11-25 had different IBANs
    # (fixed in 1.2.1), and then a different account order (opening times, fixed in 1.2.2).
    seed(seed_value=7, today=TODAY)
    first = identities()
    reset()
    seed(seed_value=7, today=date(2026, 12, 9))  # a different day, and a different number of statement rows
    assert identities() == first


@pytest.fixture
def seeded(db):
    return seed(today=TODAY)


def test_every_balance_equals_the_sum_of_its_transactions(seeded):
    for account in Account.objects.all():
        credits = account.transactions.filter(direction="CREDIT").aggregate(s=Sum("amount"))["s"] or 0
        debits = account.transactions.filter(direction="DEBIT").aggregate(s=Sum("amount"))["s"] or 0
        assert account.balance == credits - debits, account.iban


def test_balance_after_is_a_consistent_running_balance_and_never_negative(seeded):
    for account in Account.objects.all():
        running = Decimal("0")
        for tx in account.transactions.order_by("created_at", "id"):
            running += tx.signed_amount
            assert tx.balance_after == running, tx.reference
            assert running >= 0
        assert running == account.balance


def test_seeded_data_looks_like_a_real_bank(seeded):
    assert seeded["customers"] == len(CUSTOMERS)
    assert all(is_valid_uae_iban(a.iban) for a in Account.objects.all())
    assert Account.objects.filter(status="FROZEN").count() == 1  # a UI state worth testing
    assert Transaction.objects.filter(category="SALARY").exists()
    assert not Transaction.objects.filter(created_at__date__gt=TODAY).exists()  # nothing in the future


def test_demo_customers_can_log_in(api, seeded):
    response = api.post(
        "/api/auth/login/", {"email": "priya@example.com", "password": DEMO_PASSWORD}, format="json"
    )
    assert response.status_code == 200


def test_seed_command_refuses_to_run_in_production(db, settings, monkeypatch):
    settings.DEBUG = False
    monkeypatch.delenv("NOVABANK_ALLOW_SEED", raising=False)
    with pytest.raises(CommandError, match="Refusing"):
        call_command("seed")
    assert not Account.objects.exists()


def test_seed_command_refuses_to_duplicate_and_resets_on_request(db, settings):
    settings.DEBUG = True
    call_command("seed", "--today", "2026-11-22")
    with pytest.raises(CommandError, match="already exist"):
        call_command("seed")
    call_command("seed", "--reset", "--today", "2026-11-22")
    assert Account.objects.count() == sum(len(c.accounts) for c in CUSTOMERS)


def test_reset_only_removes_demo_customers(db, settings, make_user, make_account):
    settings.DEBUG = True
    real = make_account(make_user(email="real.customer@example.com"), balance="10.00")
    call_command("seed", "--today", "2026-11-22")
    call_command("seed", "--reset", "--today", "2026-11-22")
    assert Account.objects.filter(pk=real.pk).exists()


def test_reset_works_after_demo_customers_have_made_transfers(db, settings):
    """Regression: transfers protect their transactions, so reset crashed with ProtectedError."""
    from django.utils import timezone

    from payments.models import Beneficiary
    from payments.services import create_transfer

    settings.DEBUG = True
    call_command("seed", "--today", "2026-11-22")
    priya = Account.objects.get(owner__email="priya@example.com", type="CURRENT")
    aniket = Account.objects.get(owner__email="aniket@example.com")
    payee = Beneficiary.objects.create(
        owner=priya.owner,
        name="Aniket Kulkarni",
        iban=aniket.iban,
        status="ACTIVE",
        activated_at=timezone.now(),
    )
    create_transfer(
        priya.owner,
        {"from_account": priya.id, "beneficiary": payee.id, "amount": Decimal("100.00")},
        idempotency_key="before-reset",
        now=timezone.now(),
    )
    call_command("seed", "--reset", "--today", "2026-11-22")
    assert Account.objects.count() == sum(len(c.accounts) for c in CUSTOMERS)
    assert not Beneficiary.objects.exists()
