"""F2c: the other bank's answer over HTTP. Only an operator with the deliver_pacs002 permission may deliver
one, never for their own payment; customers see the result as one of five neutral reasons."""

import uuid
from datetime import timedelta
from decimal import Decimal
from itertools import count

import pytest
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.utils import timezone
from rest_framework.test import APIClient

from banking.models import Transaction
from payments.iso20022 import MAX_INBOUND_BYTES, build_pacs002
from payments.models import Beneficiary, NetworkMessage, Transfer

URL = "/api/network/pacs002/"
EXTERNAL_IBAN = "AE070331234567890123456"
ids = count(1)


@pytest.fixture
def everyday(make_account, user):
    return make_account(user, balance="80000.00")


@pytest.fixture
def payee(user):
    return Beneficiary.objects.create(
        owner=user, name="Fatima Noor", iban=EXTERNAL_IBAN, status="ACTIVE",
        activated_at=timezone.now() - timedelta(days=2),
    )  # fmt: skip


@pytest.fixture
def pay(auth_api, everyday, payee):
    def make(amount="250.00", key=None):
        body = {"from_account": everyday.id, "beneficiary": payee.id, "amount": amount}
        response = auth_api.post(
            "/api/transfers/", body, format="json", HTTP_IDEMPOTENCY_KEY=key or str(uuid.uuid4())
        )
        assert response.status_code == 201, response.content
        return Transfer.objects.get(pk=response.json()["id"])

    return make


@pytest.fixture
def operator(db, monkeypatch):
    monkeypatch.setenv("NOVABANK_OPERATOR_PASSWORD", "Ops-Desk-2026-long-enough")
    call_command("create_operator")
    client = APIClient()
    client.force_authenticate(get_user_model().objects.get(email="operator@novabank.example"))
    return client


def answer(transfer, status="ACSC", reason="", msg_id=None):
    return build_pacs002(
        transfer,
        msg_id=msg_id or f"OTHR-{next(ids)}",
        created_at=timezone.now(),
        status=status,
        reason=reason,
    )


def deliver(client, xml, content_type="application/xml"):
    return client.generic("POST", URL, xml, content_type=content_type)


# ---------- who may deliver ----------


def test_anonymous_is_401_and_a_customer_is_403(auth_api, pay):
    xml = answer(pay(), "RJCT", "AC04")
    assert deliver(APIClient(), xml).status_code == 401
    assert deliver(auth_api, xml).status_code == 403
    assert (
        Transfer.objects.get().status == "PENDING"
        and not NetworkMessage.objects.filter(direction="IN").exists()
    )


def test_an_operator_delivers_a_rejection_and_the_money_comes_back(operator, pay, everyday):
    transfer = pay("250.00")
    response = deliver(operator, answer(transfer, "RJCT", "AC04"))
    assert response.status_code == 200
    assert response.json() == {"outcome": "applied", "reference": transfer.reference, "status": "REJECTED"}
    everyday.refresh_from_db()
    # AC04 keeps the AED 2.00 fee (F4): only the amount comes back.
    assert (
        everyday.balance == Decimal("79998.00") and Transaction.objects.filter(category="REFUND").count() == 1
    )


def test_an_operator_cannot_deliver_a_result_for_their_own_payment(operator, make_account, everyday):
    staff = get_user_model().objects.get(email="operator@novabank.example")
    own = make_account(staff, balance="100.00")
    payee = Beneficiary.objects.create(
        owner=staff, name="Fatima Noor", iban=EXTERNAL_IBAN, status="ACTIVE",
        activated_at=timezone.now() - timedelta(days=2),
    )  # fmt: skip
    body = {"from_account": own.id, "beneficiary": payee.id, "amount": "50.00"}
    created = operator.post("/api/transfers/", body, format="json", HTTP_IDEMPOTENCY_KEY="own")
    transfer = Transfer.objects.get(pk=created.json()["id"])
    response = deliver(operator, answer(transfer, "RJCT", "AC04"))
    assert response.status_code == 403 and response.json()["code"] == "own_payment"
    transfer.refresh_from_db()
    assert transfer.status == "PENDING" and not Transaction.objects.filter(category="REFUND").exists()
    assert NetworkMessage.objects.get(direction="IN").outcome == "REFUSED"


# ---------- the answers ----------


def test_no_effect_answers_are_200(operator, pay):
    transfer = pay()
    assert deliver(operator, answer(transfer, "ACSC")).json()["outcome"] == "applied"
    for late in [answer(transfer, "ACCC"), answer(transfer, "ACSP")]:
        response = deliver(operator, late)
        assert response.status_code == 200 and response.json()["outcome"] == "no_effect"


@pytest.mark.parametrize(
    ("first", "then", "status", "code"),
    [
        (None, ("ZZZZ", ""), 400, "unknown_status"),
        (("ACSC", ""), ("RJCT", "AC04"), 409, "contradicts_final_status"),
        (("RJCT", "AC04"), ("RJCT", "AB08"), 409, "reason_conflict"),
    ],
)
def test_flagged_answers(operator, pay, first, then, status, code):
    transfer = pay()
    if first:
        deliver(operator, answer(transfer, *first))
    response = deliver(operator, answer(transfer, *then))
    assert response.status_code == status
    assert response.json()["code"] == code and response.json()["outcome"] == "flagged"


def test_a_message_id_used_again_with_other_content_is_409(operator, pay):
    transfer = pay()
    deliver(operator, answer(transfer, "ACSP", msg_id="OTHR-SAME"))
    response = deliver(operator, answer(transfer, "RJCT", "AC04", msg_id="OTHR-SAME"))
    assert response.status_code == 409 and response.json()["code"] == "msg_id_reused"


def test_a_repeated_message_is_200_duplicate(operator, pay):
    xml = answer(pay(), "RJCT", "AC04")
    deliver(operator, xml)
    response = deliver(operator, xml)
    assert response.status_code == 200 and response.json()["outcome"] == "duplicate"


def test_a_repeated_flagged_message_keeps_its_first_answer(operator, pay):
    transfer = pay()
    deliver(operator, answer(transfer, "ACSC"))
    contradiction = answer(transfer, "RJCT", "AC04")
    deliver(operator, contradiction)
    response = deliver(operator, contradiction)
    assert response.status_code == 409
    assert response.json()["outcome"] == "duplicate" and response.json()["code"] == "contradicts_final_status"


@pytest.mark.parametrize("case", ["unknown-payment", "invalid"])
def test_refused_answers_are_400(operator, pay, case):
    transfer = pay()
    xml = answer(transfer)
    xml = (
        xml.replace(str(transfer.uetr).encode(), str(uuid.uuid4()).encode())
        if case == "unknown-payment"
        else b"<x/>"
    )
    response = deliver(operator, xml)
    assert response.status_code == 400
    assert response.json()["code"] == ("unknown_payment" if case == "unknown-payment" else "message_invalid")


def test_over_64_kb_is_413_before_the_body_is_read(operator, pay):
    transfer = pay()
    xml = answer(transfer) + b"<!--" + b"x" * MAX_INBOUND_BYTES + b"-->"
    response = deliver(operator, xml)
    assert response.status_code == 413 and response.json()["code"] == "too_large"
    stored = NetworkMessage.objects.get(direction="IN")
    assert stored.outcome == "REFUSED" and bytes(stored.body) == b""
    assert stored.detail.startswith("too_large: Content-Length")  # refused on the header, not the parser
    assert Transfer.objects.get().status == "PENDING"


@pytest.mark.parametrize(
    "content_type", ["application/json", "text/plain", "application/x-www-form-urlencoded"]
)
def test_only_xml_is_accepted(operator, pay, content_type):
    response = deliver(operator, answer(pay()), content_type=content_type)
    assert response.status_code == 415
    assert not NetworkMessage.objects.filter(direction="IN").exists()


def test_an_old_payment_to_a_novabank_iban_with_no_account_is_refunded_over_http(operator, user, everyday):
    debit = Transaction.objects.create(
        account=everyday, direction="DEBIT", category="TRANSFER_OUT", amount=Decimal("5.00"),
        balance_after=everyday.balance, description="Transfer", reference="TRFOLD999D",
        created_at=timezone.now(),
    )  # fmt: skip
    transfer = Transfer.objects.create(
        owner=user, reference="TRFOLD999", kind="LOCAL", status="PENDING", from_account=everyday,
        creditor_name="Nobody", creditor_iban="AE650999999999999999999", amount=Decimal("5.00"),
        idempotency_key="old", request_fingerprint="x", debit=debit, created_at=timezone.now(),
    )  # fmt: skip
    assert deliver(operator, answer(transfer, "RJCT", "AC01")).json()["status"] == "REJECTED"


# ---------- what the customer sees ----------


def test_the_api_shows_the_settlement_date_and_a_neutral_reason(auth_api, operator, pay):
    transfer = pay()
    pending = auth_api.get(f"/api/transfers/{transfer.id}/").json()
    assert pending["rejection"] is None and pending["settlement_date"] == transfer.settlement_date.isoformat()
    deliver(operator, answer(transfer, "RJCT", "AB08"))
    rejected = auth_api.get(f"/api/transfers/{transfer.id}/").json()
    assert (rejected["status"], rejected["rejection"]) == ("REJECTED", "technical_problem")
    assert "AB08" not in str(rejected) and "SYSTEM" not in str(rejected)


def test_a_compliance_rejection_looks_exactly_like_an_unstated_or_unknown_one(auth_api, operator, pay):
    """RR04 (regulatory) must never be told apart from MS03 or a code NovaBank doesn't know."""
    seen = {}
    for n, code in enumerate(["RR04", "MS03", "ZZ99"]):
        key = f"same-{n}"
        transfer = pay("250.00", key=key)
        deliver(operator, answer(transfer, "RJCT", code))
        detail = auth_api.get(f"/api/transfers/{transfer.id}/").json()
        row = next(r for r in auth_api.get("/api/transfers/").json()["results"] if r["id"] == transfer.id)
        replay = auth_api.post(
            "/api/transfers/",
            {
                "from_account": detail["from_account"],
                "beneficiary": detail["beneficiary"],
                "amount": "250.00",
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY=key,
        ).json()
        seen[code] = [_without_identity(answer_) for answer_ in (detail, row, replay)]
    assert seen["RR04"] == seen["MS03"] == seen["ZZ99"]
    assert seen["RR04"][0]["rejection"] == "not_accepted"


def _without_identity(answer_: dict) -> dict:
    drop = {"id", "reference", "uetr", "created_at", "status_changed_at"}
    return {k: v for k, v in answer_.items() if k not in drop}


# ---------- the operator account ----------


def test_without_a_password_there_is_no_operator(db, monkeypatch):
    monkeypatch.delenv("NOVABANK_OPERATOR_PASSWORD", raising=False)
    call_command("create_operator")
    assert not get_user_model().objects.filter(is_staff=True).exists()


def test_the_operator_may_deliver_and_view_and_nothing_more(operator):
    staff = get_user_model().objects.get(email="operator@novabank.example")
    assert staff.is_active and not staff.is_staff and not staff.is_superuser
    assert staff.get_all_permissions() == {
        "payments.deliver_pacs002",
        "payments.view_transfer",
        "payments.view_networkmessage",
    }


def test_removing_the_password_closes_the_operator_account(operator, monkeypatch):
    monkeypatch.setenv("NOVABANK_OPERATOR_PASSWORD", "")
    call_command("create_operator")
    assert not get_user_model().objects.get(email="operator@novabank.example").is_active


def test_a_customer_is_never_turned_into_the_operator_and_the_bank_still_starts(db, monkeypatch, make_user):
    customer = make_user(email="operator@novabank.example")  # registered before the address was reserved
    monkeypatch.setenv("NOVABANK_OPERATOR_PASSWORD", "Ops-Desk-2026-long-enough")
    call_command("create_operator")  # no error: the entrypoint must not stop the API over this
    customer.refresh_from_db()
    assert not customer.has_perm("payments.deliver_pacs002") and not customer.is_staff
    assert customer.check_password("Corr3ct-Horse-Battery")


def test_nobody_can_register_with_the_banks_own_domain(api, db):
    body = {
        "email": "Operator@NovaBank.Example",
        "full_name": "Not Staff",
        "password": "Corr3ct-Horse-Battery",
    }
    response = api.post("/api/auth/register/", body, format="json")
    assert response.status_code == 400 and "email" in response.json()


def test_the_operator_cannot_use_the_admin_site(operator):
    staff = get_user_model().objects.get(email="operator@novabank.example")
    assert not staff.is_staff  # the endpoint checks the permission; the admin login has no rate limit


def test_a_new_operator_password_ends_old_sessions(db, monkeypatch, api):
    monkeypatch.setenv("NOVABANK_OPERATOR_PASSWORD", "Ops-Desk-2026-long-enough")
    call_command("create_operator")
    login = {"email": "operator@novabank.example", "password": "Ops-Desk-2026-long-enough"}
    tokens = api.post("/api/auth/login/", login, format="json").json()
    monkeypatch.setenv("NOVABANK_OPERATOR_PASSWORD", "Another-Ops-Desk-2026")
    call_command("create_operator")
    old = APIClient()
    old.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens['access']}")
    assert deliver(old, b"<x/>").status_code == 401
    assert api.post("/api/auth/refresh/", {"refresh": tokens["refresh"]}, format="json").status_code == 401


def test_switching_the_operator_off_and_on_again_does_not_bring_old_sessions_back(db, monkeypatch, api):
    monkeypatch.setenv("NOVABANK_OPERATOR_PASSWORD", "Ops-Desk-2026-long-enough")
    call_command("create_operator")
    login = {"email": "operator@novabank.example", "password": "Ops-Desk-2026-long-enough"}
    stolen = api.post("/api/auth/login/", login, format="json").json()["refresh"]
    monkeypatch.setenv("NOVABANK_OPERATOR_PASSWORD", "")
    call_command("create_operator")
    monkeypatch.setenv("NOVABANK_OPERATOR_PASSWORD", "Ops-Desk-2026-long-enough")  # the same password again
    call_command("create_operator")
    assert api.post("/api/auth/refresh/", {"refresh": stolen}, format="json").status_code == 401


@pytest.mark.parametrize("length", ["\u00b2", "1e3", "-1", ""])
def test_a_strange_content_length_is_refused_not_a_500(operator, length):
    response = operator.generic("POST", URL, b"<x/>", content_type="application/xml", CONTENT_LENGTH=length)
    assert response.status_code in {400, 413}


@pytest.mark.parametrize("content_type", ["application/xml; charset=utf-8", "Application/XML"])
def test_xml_with_a_charset_or_in_capitals_is_accepted(operator, pay, content_type):
    assert deliver(operator, answer(pay(), "ACSC"), content_type=content_type).status_code == 200


def test_a_weak_operator_password_is_refused(db, monkeypatch):
    monkeypatch.setenv("NOVABANK_OPERATOR_PASSWORD", "password")
    with pytest.raises(CommandError):
        call_command("create_operator")
    assert not get_user_model().objects.exists()
