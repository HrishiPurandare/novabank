"""Safe payment data (F1b): text that can't break a payment message, the new-payee limit per IBAN,
NovaBank IBANs with no account, and a last check that every payment to another bank has a valid message."""

import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone
from lxml import etree

from banking.iban import make_uae_iban
from banking.models import Account, Transaction
from payments.iso20022 import NAMESPACE, build_pacs008, validate
from payments.models import Beneficiary, Transfer

URL = "/api/transfers/"
EXTERNAL_IBAN = "AE070331234567890123456"  # another UAE bank
TEXT_ERROR = "Use letters, numbers and punctuation only, on one line."
NS = {"p": NAMESPACE}


@pytest.fixture
def current(make_account, user):
    return make_account(user, balance="80000.00")


@pytest.fixture
def payee(user):
    def make(iban=EXTERNAL_IBAN, name="Rohit Patil", hours_ago=48):
        return Beneficiary.objects.create(
            owner=user,
            name=name,
            iban=iban,
            status="ACTIVE",
            activated_at=timezone.now() - timedelta(hours=hours_ago),
        )

    return make


def send(api, account, beneficiary, amount="1.00", remarks=""):
    body = {"from_account": account.id, "beneficiary": beneficiary.id, "amount": amount, "remarks": remarks}
    return api.post(URL, body, format="json", HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()))


def nothing_moved(account, balance="80000.00") -> bool:
    account.refresh_from_db()
    return account.balance == Decimal(balance) and not Transfer.objects.exists()


# ---------- D-2: text that a payment message can't carry is refused ----------


@pytest.mark.parametrize(
    "remark",
    [
        "rent\x01june",
        "rent\tjune",
        "rent\njune",
        "rent\uffffjune",
        "rent\u2028june",
        "\u202eenuj tner",
        "rent\u200bjune",
        "rent\ue000june",
    ],
    ids=[
        "U+0001",
        "tab",
        "line-break",
        "U+FFFF",
        "line-separator",
        "right-to-left-override",
        "zero-width-space",
        "private-use",
    ],
)
def test_a_remark_with_a_control_character_in_the_middle_is_refused(auth_api, current, payee, remark):
    response = send(auth_api, current, payee(), remarks=remark)
    assert response.status_code == 400 and response.json()["remarks"] == [TEXT_ERROR]
    assert nothing_moved(current)


def test_a_line_break_at_the_end_is_trimmed_not_refused(auth_api, current, payee):
    response = send(auth_api, current, payee(), remarks="rent\n")
    assert response.status_code == 201 and response.json()["remarks"] == "rent"


@pytest.mark.parametrize("field", ["name", "nickname"])
def test_a_payee_name_or_nickname_with_a_control_character_is_refused(auth_api, field, mailoutbox):
    body = {"name": "Rohit Patil", "iban": EXTERNAL_IBAN, field: "Rohit\x01Patil"}
    response = auth_api.post("/api/beneficiaries/", body, format="json")
    assert response.status_code == 400 and response.json()[field] == [TEXT_ERROR]
    assert not Beneficiary.objects.exists() and not mailoutbox


def test_a_persian_name_with_a_zero_width_non_joiner_is_accepted(auth_api, mailoutbox):
    body = {"name": "\u0645\u06cc\u200c\u0631\u0648\u0645", "iban": EXTERNAL_IBAN}  # needed to write Persian
    assert auth_api.post("/api/beneficiaries/", body, format="json").status_code == 201


def test_an_older_payee_name_with_a_control_character_still_pays_with_a_valid_message(
    auth_api, current, payee
):
    old = payee(name="Rohit\x01Patil")  # saved before 1.2.3 refused such names
    assert send(auth_api, current, old).status_code == 201
    xml = build_pacs008(Transfer.objects.get())
    assert validate(xml) == []
    assert etree.fromstring(xml).findtext(".//p:Cdtr/p:Nm", namespaces=NS) == "RohitPatil"


def test_an_older_remark_of_only_a_control_character_leaves_the_remittance_out(auth_api, current, payee):
    send(auth_api, current, payee(), remarks="rent")
    Transfer.objects.update(remarks="\x01")  # saved before 1.2.3, so its message is built when asked for
    xml = build_pacs008(Transfer.objects.get())
    assert validate(xml) == [] and b"RmtInf" not in xml


def test_arabic_and_xml_symbols_come_back_exactly_from_the_message(auth_api, current, payee):
    remark = "فاتورة & <114>"
    transfer = send(auth_api, current, payee(name='Tom & Jerry <Trading> "LLC"'), remarks=remark).json()
    xml = auth_api.get(f"{URL}{transfer['id']}/pacs008/").content
    assert validate(xml) == []
    tree = etree.fromstring(xml)
    assert tree.findtext(".//p:RmtInf/p:Ustrd", namespaces=NS) == remark
    assert tree.findtext(".//p:Cdtr/p:Nm", namespaces=NS) == 'Tom & Jerry <Trading> "LLC"'


# ---------- names: 140 for new customers; older names up to 150 still pay ----------


def test_registration_refuses_141_characters_and_accepts_140(api, db):
    def register(name):
        body = {"email": f"{len(name)}@example.com", "full_name": name, "password": "Corr3ct-Horse-Battery"}
        return api.post("/api/auth/register/", body, format="json")

    too_long = register("N" * 141)
    assert too_long.status_code == 400 and "full_name" in too_long.json()
    assert register("N" * 140).status_code == 201


def test_registration_refuses_a_control_character_in_the_name(api, db):
    body = {"email": "x@example.com", "full_name": "Priya\x01Khan", "password": "Corr3ct-Horse-Battery"}
    response = api.post("/api/auth/register/", body, format="json")
    assert response.status_code == 400 and response.json()["full_name"] == [TEXT_ERROR]


def test_an_older_150_character_name_still_pays_with_a_valid_message(auth_api, user, current, payee):
    type(user).objects.filter(pk=user.pk).update(full_name="S" * 150)
    response = send(auth_api, current, payee())
    assert response.status_code == 201, response.content
    xml = build_pacs008(Transfer.objects.get())
    assert validate(xml) == []
    assert etree.fromstring(xml).findtext(".//p:Dbtr/p:Nm", namespaces=NS) == "S" * 140


# ---------- D-4: the AED 10,000 follows the IBAN, so re-adding a payee resets nothing ----------


def readd(beneficiary):
    """Delete the payee, add the same IBAN again and confirm it now (what the API does, step by step)."""
    owner, iban, name = beneficiary.owner, beneficiary.iban, beneficiary.name
    beneficiary.delete()
    return Beneficiary.objects.create(
        owner=owner, name=name, iban=iban, status="ACTIVE", activated_at=timezone.now()
    )


def test_a_readded_payee_does_not_get_a_fresh_10000(auth_api, current, payee):
    first = payee(hours_ago=1)
    assert send(auth_api, current, first, amount="10000.00").status_code == 201
    response = send(auth_api, current, readd(first), amount="0.01")
    assert response.status_code == 400 and response.json()["code"] == "new_beneficiary_limit"


def test_a_readded_payee_keeps_what_is_left_of_the_10000(auth_api, current, payee):
    first = payee(hours_ago=1)
    assert send(auth_api, current, first, amount="1.00").status_code == 201
    again = readd(first)
    assert send(auth_api, current, again, amount="9999.00").status_code == 201
    assert send(auth_api, current, again, amount="0.01").json()["code"] == "new_beneficiary_limit"


def test_a_trusted_payee_readded_counts_what_was_sent_in_the_last_24_hours(auth_api, current, payee):
    trusted = payee(hours_ago=24 * 30)  # confirmed last month: no limit
    assert send(auth_api, current, trusted, amount="15000.00").status_code == 201
    Transfer.objects.update(created_at=timezone.now() - timedelta(hours=1))
    response = send(auth_api, current, readd(trusted), amount="0.01")
    assert response.json()["code"] == "new_beneficiary_limit"
    assert "AED 0.00 more" in response.json()["detail"]


def test_money_sent_more_than_24_hours_ago_no_longer_counts(auth_api, current, payee):
    trusted = payee(hours_ago=24 * 30)
    assert send(auth_api, current, trusted, amount="10000.00").status_code == 201
    Transfer.objects.update(created_at=timezone.now() - timedelta(hours=24, seconds=1))
    assert send(auth_api, current, readd(trusted), amount="10000.00").status_code == 201


# ---------- D-5: a NovaBank IBAN with no account behind it ----------


def test_a_novabank_iban_with_no_account_is_refused_like_a_frozen_account(
    auth_api, current, payee, make_user, make_account
):
    missing = payee(iban=make_uae_iban("9999999999999999"))  # bank code 999, no such account
    frozen_account = make_account(make_user(email="aniket@example.com"), status="FROZEN")
    frozen = payee(iban=frozen_account.iban, name="Aniket Kulkarni")

    no_account, to_frozen = send(auth_api, current, missing), send(auth_api, current, frozen)
    assert no_account.status_code == to_frozen.status_code == 400
    assert no_account.json() == to_frozen.json()  # same code and text: nothing to learn from it
    assert no_account.json()["code"] == "destination_unavailable"
    assert nothing_moved(current)


def test_from_a_frozen_account_both_give_the_same_answer_too(
    auth_api, current, payee, make_user, make_account
):
    Account.objects.filter(pk=current.pk).update(status="FROZEN")
    missing = payee(iban=make_uae_iban("9999999999999999"))
    frozen = payee(iban=make_account(make_user(email="aniket@example.com"), status="FROZEN").iban)
    assert send(auth_api, current, missing).json() == send(auth_api, current, frozen).json()


def test_a_novabank_iban_with_an_account_is_internal_and_another_bank_is_local(
    auth_api, current, payee, make_user, make_account
):
    aniket = make_account(make_user(email="aniket@example.com"), balance="0.00")
    internal = send(auth_api, current, payee(iban=aniket.iban, name="Aniket Kulkarni")).json()
    local = send(auth_api, current, payee()).json()
    assert (internal["kind"], internal["status"]) == ("INTERNAL", "COMPLETED")
    assert (local["kind"], local["status"]) == ("LOCAL", "PENDING")


# ---------- the last guard: no money moves for a payment whose message would be invalid ----------


def test_an_older_payee_with_an_arabic_digit_iban_is_refused_before_any_debit(
    auth_api, current, payee, caplog
):
    arabic = "AE" + EXTERNAL_IBAN[2:].translate(str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩"))
    response = send(auth_api, current, payee(iban=arabic))  # saved before 1.2.3 refused such IBANs
    assert response.status_code == 400
    assert response.json() == {
        "code": "payment_message_invalid",
        "detail": "We can't send this payment with these details. Nothing was taken. "
        "Remove this payee and add it again.",
    }
    assert nothing_moved(current) and not Transaction.objects.exists()
    assert "refused, invalid pacs.008" in caplog.text and arabic not in caplog.text  # no IBAN in the log
