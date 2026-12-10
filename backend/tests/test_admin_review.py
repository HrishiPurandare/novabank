"""F3: what staff review in the admin. Read-only: looking at a payment never moves money."""

from datetime import date

import pytest
from django.contrib.admin.sites import site

from banking.models import Account, Transaction
from payments.models import NetworkMessage, Transfer
from tests.test_fees import pay
from tests.test_result_emails import answer, everyday, payee  # noqa: F401 - fixtures


@pytest.fixture
def staff(admin_client):
    return admin_client  # a superuser: if even they can't edit, nobody can


@pytest.mark.parametrize("model", [Transfer, NetworkMessage, Transaction])
def test_payments_messages_and_statement_lines_are_read_only(model, rf, admin_user):
    request = rf.get("/")
    request.user = admin_user
    model_admin = site._registry[model]
    assert not model_admin.has_add_permission(request)
    assert not model_admin.has_change_permission(request)
    assert not model_admin.has_delete_permission(request)


def test_an_account_balance_and_iban_cannot_be_edited(rf, admin_user):
    request = rf.get("/")
    request.user = admin_user
    assert {"balance", "iban", "owner", "currency"} <= set(
        site._registry[Account].get_readonly_fields(request)
    )
    assert not site._registry[Account].has_add_permission(request)


def test_the_review_lists_find_flagged_unclassified_and_late(staff, user, everyday, payee):  # noqa: F811
    flagged = pay(user, everyday, payee)
    answer(flagged, "XXXX")  # unknown status: flagged
    unclassified = pay(user, everyday, payee)
    answer(unclassified, "RJCT", "ZZ99")
    late = pay(user, everyday, payee)
    Transfer.objects.filter(pk=late.pk).update(settlement_date=date(2026, 1, 1))

    page = staff.get("/admin/payments/networkmessage/?review=yes").content.decode()
    assert "XXXX" in page and "ZZ99" not in page
    page = staff.get("/admin/payments/transfer/?rejection_cause__exact=UNCLASSIFIED").content.decode()
    assert unclassified.reference in page and late.reference not in page
    page = staff.get("/admin/payments/transfer/?late=yes").content.decode()
    assert late.reference in page and flagged.reference not in page and unclassified.reference not in page
