"""Smoke test for the running Docker stack: the whole bank, through nginx, like a customer would use it.

    python3 e2e/smoke.py                      # against http://localhost:8080 and Mailpit on :8025
    NOVABANK_OPERATOR_PASSWORD=... python3 e2e/smoke.py   # also the other bank's answers (operator)
    BASE_URL=... MAILPIT_URL=... python3 e2e/smoke.py

Standard library only, so it runs on any machine or CI runner without installing anything.
Safe to run repeatedly: every run adds its own uniquely named beneficiary, moves AED 1.00, and registers
one throwaway customer (no accounts, a random password that isn't kept). Meant for a fresh stack: on a
long-lived one those customers pile up. Logins are rate-limited, so leave a minute between runs.
Exit code 0 = every check passed, 1 = at least one failed.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from xml.etree import ElementTree

BASE = os.getenv("BASE_URL", "http://localhost:8080").rstrip("/")
MAILPIT = os.getenv("MAILPIT_URL", "http://localhost:8025").rstrip("/")
PASSWORD = "NovaBank-Demo-2026"  # noqa: S105 - published password of the fictional demo customers
PACS008 = "{urn:iso:std:iso:20022:tech:xsd:pacs.008.001.08}"
PACS002_NS = "urn:iso:std:iso:20022:tech:xsd:pacs.002.001.16"
OPERATOR_PASSWORD = os.getenv("NOVABANK_OPERATOR_PASSWORD", "")  # never published: from the environment

for _url in (BASE, MAILPIT):  # urllib also opens file:// URLs; only ever talk HTTP(S)
    if not _url.startswith(("http://", "https://")):
        raise SystemExit(f"Only http(s) URLs are allowed: {_url}")


@dataclass
class Response:
    status: int
    headers: dict[str, str]
    body: bytes

    def json(self):
        return json.loads(self.body)

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace")


def request(method: str, url: str, *, token: str = "", body=None, headers=None) -> Response:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)  # noqa: S310 - schemes checked above
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    for name, value in (headers or {}).items():
        req.add_header(name, value)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:  # noqa: S310 - schemes checked above
            return Response(resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read())
    except urllib.error.HTTPError as err:  # 4xx/5xx still have a body worth reading
        return Response(err.code, {k.lower(): v for k, v in err.headers.items()}, err.read())


@dataclass
class Report:
    results: list[tuple[bool, str, str]] = field(default_factory=list)

    def check(self, ok: bool, name: str, detail: str = "") -> bool:
        self.results.append((ok, name, detail))
        print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))
        return ok


def uae_iban(bank_code: str, account_number: str) -> str:
    """A valid UAE IBAN: ISO 13616 mod-97 check digits (A=10, E=14)."""
    bban = bank_code + account_number
    check = 98 - int(bban + "101400") % 97
    return f"AE{check:02d}{bban}"


def login(email: str, password: str = PASSWORD) -> str:
    response = request("POST", f"{BASE}/api/auth/login/", body={"email": email, "password": password})
    if response.status != 200:
        raise SystemExit(f"Cannot log in as {email}: HTTP {response.status} {response.text[:200]}")
    return response.json()["access"]


def otp_from_mailpit(to: str, beneficiary_name: str, timeout_s: float = 10) -> str | None:
    """Poll Mailpit's API for the code email (sending is synchronous, but don't depend on that)."""
    deadline = time.monotonic() + timeout_s
    pattern = re.compile(rf"Your code to add {re.escape(beneficiary_name)} is (\d{{6}})")
    while time.monotonic() < deadline:
        search = request("GET", f"{MAILPIT}/api/v1/search?query=to:{to}").json()
        for message in search.get("messages", []):
            full = request("GET", f"{MAILPIT}/api/v1/message/{message['ID']}").json()
            match = pattern.search(full.get("Text", ""))
            if match:
                return match.group(1)
        time.sleep(0.5)
    return None


def mail_containing(to: str, text: str, timeout_s: float = 10) -> dict | None:
    """The first Mailpit message to `to` whose text contains `text` (emails go out after the commit)."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        search = request("GET", f"{MAILPIT}/api/v1/search?query=to:{to}").json()
        for message in search.get("messages", []):
            full = request("GET", f"{MAILPIT}/api/v1/message/{message['ID']}").json()
            if text in full.get("Text", ""):
                return full
        time.sleep(0.5)
    return None


def pacs002(transfer: dict, status: str, reason: str) -> bytes:
    """The other bank's answer, as it would send it (ISO 20022 pacs.002.001.16)."""
    ref = transfer["reference"]
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Document xmlns="{PACS002_NS}"><FIToFIPmtStsRpt>
<GrpHdr><MsgId>SMOKE-{uuid.uuid4().hex[:20]}</MsgId><CreDtTm>2026-12-10T12:00:00+04:00</CreDtTm></GrpHdr>
<OrgnlGrpInfAndSts><OrgnlMsgId>MSG-{ref}</OrgnlMsgId><OrgnlMsgNmId>pacs.008.001.08</OrgnlMsgNmId></OrgnlGrpInfAndSts>
<TxInfAndSts><OrgnlEndToEndId>{ref}</OrgnlEndToEndId><OrgnlUETR>{transfer["uetr"]}</OrgnlUETR>
<TxSts>{status}</TxSts><StsRsnInf><Rsn><Cd>{reason}</Cd></Rsn></StsRsnInf></TxInfAndSts>
</FIToFIPmtStsRpt></Document>""".encode()


def deliver(token: str, xml: bytes) -> Response:
    req = urllib.request.Request(f"{BASE}/api/network/pacs002/", data=xml, method="POST")  # noqa: S310
    req.add_header("Content-Type", "application/xml")
    req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:  # noqa: S310 - schemes checked above
            return Response(resp.status, dict(resp.headers.items()), resp.read())
    except urllib.error.HTTPError as err:
        return Response(err.code, dict(err.headers.items()), err.read())


def main() -> int:
    report = Report()
    check = report.check
    run_id = str(int(time.time() * 1000))[-12:]

    print(f"Smoke test against {BASE} (mail: {MAILPIT})\n\nThe web server")
    home = request("GET", f"{BASE}/")
    check(home.status == 200 and "text/html" in home.headers.get("content-type", ""), "serves the app")
    csp = home.headers.get("content-security-policy", "")
    check("script-src 'self'" in csp and "frame-ancestors 'none'" in csp, "sends a strict CSP", csp)
    for header, value in [
        ("x-content-type-options", "nosniff"),
        ("x-frame-options", "DENY"),
        ("referrer-policy", "same-origin"),
    ]:
        check(
            home.headers.get(header) == value, f"sends {header}: {value}", home.headers.get(header, "missing")
        )
    # The CSP blocks inline scripts and handlers, so the page must not contain any (day 17's styles bug).
    inline = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>|\son[a-z]+\s*=", home.text, re.IGNORECASE)
    check(not inline, "page has no inline scripts or event handlers", ", ".join(inline))
    check(
        home.headers.get("server", "") == "nginx",
        "doesn't reveal the nginx version",
        home.headers.get("server", ""),
    )
    deep = request("GET", f"{BASE}/accounts/1?direction=DEBIT")
    check(deep.status == 200 and "<lb-root" in deep.text, "deep links load the app (no 404 on refresh)")
    asset = re.search(r'src="(main-[A-Z0-9]+\.js)"', home.text)
    if check(bool(asset), "app bundle has a hashed name"):
        cache = request("GET", f"{BASE}/{asset.group(1)}").headers.get("cache-control", "")
        check("immutable" in cache, "hashed files are cached for a long time", cache)
    check("no-cache" in home.headers.get("cache-control", ""), "index.html is always revalidated")

    print("\nThe API, through nginx")
    health = request("GET", f"{BASE}/api/health/")
    check(
        health.status == 200 and health.json() == {"status": "ok", "database": "ok"},
        "health: API and Postgres up",
    )
    check(request("GET", f"{BASE}/api/accounts/").status == 401, "data needs a login")
    wrong = request(
        "POST", f"{BASE}/api/auth/login/", body={"email": "priya@example.com", "password": "wrong"}
    )
    check(wrong.status == 401, "a wrong password is refused")
    check(request("GET", f"{BASE}/static/admin/css/base.css").status == 200, "Django static files are served")

    priya, aniket = login("priya@example.com"), login("aniket@example.com")
    accounts = request("GET", f"{BASE}/api/accounts/", token=priya).json()["results"]
    check(len(accounts) == 2, "Priya sees her 2 accounts", str(len(accounts)))
    aniket_account = request("GET", f"{BASE}/api/accounts/", token=aniket).json()["results"][0]["id"]
    check(
        request("GET", f"{BASE}/api/accounts/{aniket_account}/", token=priya).status == 404,
        "Priya can't open Aniket's account (404, not 403)",
    )

    print("\nAdd a beneficiary with the emailed code (SMTP -> Mailpit)")
    name = f"Smoke Test {run_id}"
    iban = uae_iban("033", run_id.rjust(16, "0"))  # bank 033: another bank, so a pacs.008 is made
    created = request("POST", f"{BASE}/api/beneficiaries/", token=priya, body={"name": name, "iban": iban})
    if not check(
        created.status == 201 and created.json()["status"] == "PENDING",
        "beneficiary created, pending",
        created.text[:200],
    ):
        return finish(report)
    beneficiary = created.json()["id"]
    code = otp_from_mailpit("priya@example.com", name)
    if not check(code is not None, "the code email arrived in Mailpit"):
        return finish(report)
    wrong_code = "000000" if code != "000000" else "111111"
    bad = request(
        "POST", f"{BASE}/api/beneficiaries/{beneficiary}/confirm/", token=priya, body={"otp": wrong_code}
    )
    check(bad.status == 400 and bad.json().get("code") == "otp_invalid", "a wrong code is refused")
    ok = request("POST", f"{BASE}/api/beneficiaries/{beneficiary}/confirm/", token=priya, body={"otp": code})
    check(ok.status == 200 and ok.json()["status"] == "ACTIVE", "the right code confirms it")

    print("\nSend money: limits, idempotency, ISO 20022")
    # The richest active account, and say so if even that can't cover the test: with too little money
    # the bank answers insufficient_funds first, and the limit check below would fail for the wrong reason.
    source = max((a for a in accounts if a["status"] == "ACTIVE"), key=lambda a: Decimal(a["balance"]))
    if not check(
        Decimal(source["balance"]) >= Decimal("10002.01"),  # AED 10,000.01 plus the AED 2.00 fee
        "precondition: an account with at least AED 10,002.01",
        f"richest has {source['balance']}; reseed the demo data",
    ):
        return finish(report)
    too_much = request(
        "POST", f"{BASE}/api/transfers/", token=priya, headers={"Idempotency-Key": str(uuid.uuid4())},
        body={"from_account": source["id"], "beneficiary": beneficiary, "amount": "10000.01"},
    )  # fmt: skip
    check(
        too_much.json().get("code") == "new_beneficiary_limit",
        "AED 10,000.01 to a new beneficiary is refused",
    )

    key = str(uuid.uuid4())
    body = {"from_account": source["id"], "beneficiary": beneficiary, "amount": "1.00", "remarks": "smoke"}
    first = request(
        "POST", f"{BASE}/api/transfers/", token=priya, body=body, headers={"Idempotency-Key": key}
    )
    if not check(first.status == 201, "AED 1.00 sent", first.text[:200]):
        return finish(report)
    transfer = first.json()
    again = request(
        "POST", f"{BASE}/api/transfers/", token=priya, body=body, headers={"Idempotency-Key": key}
    )
    check(
        again.status == 201
        and again.headers.get("idempotent-replayed") == "true"
        and again.json()["id"] == transfer["id"],
        "the same Idempotency-Key replays it instead of paying twice",
    )
    after = request("GET", f"{BASE}/api/accounts/{source['id']}/", token=priya).json()
    # AED 1.00 and the AED 2.00 fee for another bank. Money is never a float, here either.
    expected = str(Decimal(source["balance"]) - Decimal("3.00"))
    check(
        after["balance"] == expected,
        "the balance went down by exactly AED 1.00 and the AED 2.00 fee (once)",
        f"{after['balance']} != {expected}",
    )
    statement = request(
        "GET", f"{BASE}/api/accounts/{source['id']}/transactions/?search={run_id}", token=priya
    )
    rows = statement.json()["results"] if statement.status == 200 else []
    check(
        len(rows) == 1 and rows[0]["direction"] == "DEBIT" and rows[0]["amount"] == "1.00",
        "the statement shows exactly one AED 1.00 debit for it",
        f"{len(rows)} rows",
    )

    xml = request("GET", f"{BASE}/api/transfers/{transfer['id']}/pacs008/", token=priya)
    check(xml.status == 200 and "xml" in xml.headers.get("content-type", ""), "pacs.008 XML is returned")
    try:
        # Our own API's response; Python's expat doesn't resolve external entities (no XXE).
        root = ElementTree.fromstring(xml.body)  # noqa: S314
        uetr = root.findtext(f".//{PACS008}UETR")
        amount = root.find(f".//{PACS008}IntrBkSttlmAmt")
        check(uetr == transfer["uetr"], "its UETR matches the transfer", f"{uetr} != {transfer['uetr']}")
        check(
            amount is not None and amount.text == "1.00" and amount.get("Ccy") == "AED",
            "its settlement amount is AED 1.00",
        )
    except ElementTree.ParseError as err:
        check(False, "pacs.008 is well-formed XML", str(err))

    print("\nA customer changes their own daily limit (code from Mailpit)")
    email = f"smoke-limits-{run_id}@example.com"  # registered for this run, so a demo customer is untouched
    password = f"Smoke-{secrets.token_hex(8)}"
    registered = request(
        "POST", f"{BASE}/api/auth/register/",
        body={"email": email, "full_name": "Smoke Limits", "password": password},
    )  # fmt: skip
    if not check(registered.status == 201, "a new customer registers", registered.text[:200]):
        return finish(report)
    customer = login(email, password)
    limits = request("GET", f"{BASE}/api/limits/", token=customer).json()
    check(
        (limits.get("daily_limit"), limits.get("left_today"), limits.get("scheduled"))
        == ("50000.00", "50000.00", None),
        "they read their limit: AED 50,000.00, all of it left",
        str(limits),
    )
    asked = request("POST", f"{BASE}/api/limits/changes/", token=customer, body={"amount": "20000"})
    if not check(
        asked.status == 201 and asked.json().get("status") == "WAITING_FOR_CODE",
        "lowering to AED 20,000 waits for a code",
        asked.text[:200],
    ):
        return finish(report)
    mail = mail_containing(email, "Your code to change your daily limit to AED 20,000.00 is ")
    code = re.search(r"is (\d{6})\.", mail.get("Text", "")) if mail else None
    if not check(code is not None, "the limit code email arrived in Mailpit"):
        return finish(report)
    confirmed = request(
        "POST", f"{BASE}/api/limits/changes/{asked.json()['id']}/confirm/",
        token=customer, body={"otp": code.group(1)},
    )  # fmt: skip
    check(
        confirmed.status == 200 and confirmed.json().get("status") == "ACTIVE",
        "the code confirms it, and a lowering applies at once",
        confirmed.text[:200],
    )
    now = request("GET", f"{BASE}/api/limits/", token=customer).json().get("daily_limit")
    check(now == "20000.00", "their limit is now AED 20,000.00", str(now))
    saras = request("GET", f"{BASE}/api/limits/", token=priya).json().get("daily_limit")
    check(saras == "50000.00", "Priya's limit stays AED 50,000.00", str(saras))

    print("\nThe other bank answers (pacs.002 through the operator)")
    if not OPERATOR_PASSWORD:
        print("  SKIP  NOVABANK_OPERATOR_PASSWORD isn't set, so there is no operator to deliver answers")
        return finish(report)
    as_customer = deliver(priya, pacs002(transfer, "RJCT", "AB08"))
    check(as_customer.status == 403, "a customer can't deliver an answer", str(as_customer.status))
    operator = login("operator@novabank.example", OPERATOR_PASSWORD)

    def balance() -> Decimal:
        return Decimal(request("GET", f"{BASE}/api/accounts/{source['id']}/", token=priya).json()["balance"])

    before = balance()
    answered = deliver(operator, pacs002(transfer, "RJCT", "AB08"))
    status = request("GET", f"{BASE}/api/transfers/{transfer['id']}/", token=priya).json()
    check(
        answered.status == 200
        and balance() == before + Decimal("3.00")
        and (status["status"], status["rejection"], status["fee_refunded"])
        == ("REJECTED", "technical_problem", True),
        "AB08 (system failure) gives AED 1.00 and the AED 2.00 fee back",
        f"HTTP {answered.status}, {status.get('status')}, {status.get('fee_refunded')}",
    )
    email = mail_containing("priya@example.com", transfer["reference"])
    check(
        email is not None and email.get("Subject") == "NovaBank: your payment wasn't accepted",
        "the customer gets the result email",
    )

    made = request(
        "POST", f"{BASE}/api/transfers/", token=priya, headers={"Idempotency-Key": str(uuid.uuid4())},
        body={"from_account": source["id"], "beneficiary": beneficiary, "amount": "1.00"},
    )  # fmt: skip
    if not check(made.status == 201, "a second AED 1.00 sent, to be refused", made.text[:200]):
        return finish(report)
    second = made.json()
    before = balance()
    answered = deliver(operator, pacs002(second, "RJCT", "AC01"))
    status = request("GET", f"{BASE}/api/transfers/{second['id']}/", token=priya).json()
    check(
        answered.status == 200 and balance() == before + Decimal("1.00") and status["fee_refunded"] is False,
        "AC01 (wrong account) gives AED 1.00 back and keeps the fee",
        f"HTTP {answered.status}, fee_refunded {status.get('fee_refunded')}",
    )
    return finish(report)


def finish(report: Report) -> int:
    failed = [name for ok, name, _ in report.results if not ok]
    print(f"\n{len(report.results) - len(failed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
