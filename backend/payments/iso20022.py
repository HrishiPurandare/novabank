"""ISO 20022 messages exchanged with other banks.

pacs.008.001.08 moves a customer's money to another bank. NovaBank builds one for every LOCAL transfer
(to another UAE bank). The XML is a pure function of the transfer, so the same transfer always gives
byte-identical XML (and golden-file tests can compare it).

pacs.002.001.16 is the other bank's answer: accepted, rejected (with a reason code) or still in progress.
`parse_pacs002` is the only way one is read; `build_pacs002` makes one for tests and the simulated bank.
"""

import re
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import cache
from pathlib import Path
from zoneinfo import ZoneInfo

from lxml import etree

from payments.models import Transfer

NAMESPACE = "urn:iso:std:iso:20022:tech:xsd:pacs.008.001.08"
SCHEMA_PATH = Path(__file__).resolve().parent / "schemas" / "pacs.008.001.08.subset.xsd"
PACS002_NAMESPACE = "urn:iso:std:iso:20022:tech:xsd:pacs.002.001.16"
PACS002_SCHEMA_PATH = SCHEMA_PATH.with_name("pacs.002.001.16.subset.xsd")
PACS008_NAME = "pacs.008.001.08"  # what a pacs.002 names as the original message (OrgnlMsgNmId)
MAX_INBOUND_BYTES = 64 * 1024  # a one-payment status report is under 2 KB; refuse anything big unread
NOVABANK_BIC = "NOVAAEADXXX"  # fictional BIC for the fictional bank
DUBAI = ZoneInfo("Asia/Dubai")
CUT_OFF = time(14, 0)  # policy: "made before 2:00 PM on a business day are credited the same day"
WEEKEND = {5, 6}  # Saturday and Sunday, the UAE weekend since 2022
# Characters XML 1.0 can't carry. New input can't contain them (core.text); older names might.
XML_ILLEGAL = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
MAX_NAME = 140  # ISO 20022 Max140Text; customer names may be 150


def _name(text: str) -> str:
    return XML_ILLEGAL.sub("", text)[:MAX_NAME]


def settlement_date(created_at: datetime) -> date:
    """Same business day before 14:00 Dubai time; otherwise the next business day.

    Public holidays aren't modelled (a real bank would read them from a holiday calendar).
    """
    local = created_at.astimezone(DUBAI)
    day = local.date()
    if day.weekday() not in WEEKEND and local.time() < CUT_OFF:
        return day
    day += timedelta(days=1)
    while day.weekday() in WEEKEND:
        day += timedelta(days=1)
    return day


def _sub(parent, tag: str, text: str | None = None, namespace: str = NAMESPACE, **attrs):
    element = etree.SubElement(parent, f"{{{namespace}}}{tag}", **attrs)
    if text is not None:
        element.text = text  # lxml escapes &, < and > for us: names can't break or inject into the XML
    return element


def _iban_account(parent, tag: str, iban: str) -> None:
    _sub(_sub(_sub(parent, tag), "Id"), "IBAN", iban)


def build_pacs008(transfer: Transfer) -> bytes:
    if transfer.kind != Transfer.Kind.LOCAL:
        raise ValueError("Only transfers to other banks travel as pacs.008 messages.")
    document = etree.Element(f"{{{NAMESPACE}}}Document", nsmap={None: NAMESPACE})
    message = _sub(document, "FIToFICstmrCdtTrf")

    header = _sub(message, "GrpHdr")
    _sub(header, "MsgId", f"MSG-{transfer.reference}")
    _sub(header, "CreDtTm", transfer.created_at.astimezone(DUBAI).isoformat(timespec="seconds"))
    _sub(header, "NbOfTxs", "1")
    _sub(_sub(header, "SttlmInf"), "SttlmMtd", "CLRG")  # settled through the local clearing system

    tx = _sub(message, "CdtTrfTxInf")
    payment_id = _sub(tx, "PmtId")
    _sub(payment_id, "InstrId", transfer.reference)
    _sub(payment_id, "EndToEndId", transfer.reference)
    _sub(payment_id, "UETR", str(transfer.uetr))
    _sub(tx, "IntrBkSttlmAmt", f"{transfer.amount:.2f}", Ccy=transfer.currency)
    # Stored when the payment is made (1.3.0); payments made earlier are given the date they always had.
    _sub(tx, "IntrBkSttlmDt", (transfer.settlement_date or settlement_date(transfer.created_at)).isoformat())
    _sub(tx, "ChrgBr", "SLEV")  # charges follow the clearing system's service level
    _sub(_sub(tx, "Dbtr"), "Nm", _name(transfer.owner.full_name))
    _iban_account(tx, "DbtrAcct", transfer.from_account.iban)
    _sub(_sub(_sub(tx, "DbtrAgt"), "FinInstnId"), "BICFI", NOVABANK_BIC)
    # The creditor's bank is identified by the 3-digit UAE bank code inside its IBAN (characters 5-7).
    creditor_agent = _sub(_sub(tx, "CdtrAgt"), "FinInstnId")
    _sub(_sub(creditor_agent, "Othr"), "Id", f"AE-BANK-{transfer.creditor_iban[4:7]}")
    _sub(_sub(tx, "Cdtr"), "Nm", _name(transfer.creditor_name))
    _iban_account(tx, "CdtrAcct", transfer.creditor_iban)
    if remarks := XML_ILLEGAL.sub("", transfer.remarks):
        _sub(_sub(tx, "RmtInf"), "Ustrd", remarks)

    return etree.tostring(document, xml_declaration=True, encoding="UTF-8", pretty_print=True)


@cache
def _schema() -> etree.XMLSchema:
    return etree.XMLSchema(etree.parse(str(SCHEMA_PATH), _safe_parser()))


@cache
def _pacs002_schema() -> etree.XMLSchema:
    return etree.XMLSchema(etree.parse(str(PACS002_SCHEMA_PATH), _safe_parser()))


def _safe_parser(**options) -> etree.XMLParser:
    """Never resolve entities or fetch from the network when parsing XML (XXE protection)."""
    return etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, **options)


def _inbound_parser() -> etree.XMLParser:
    # Comments and processing instructions are dropped while parsing, so the schema and the code read the
    # same text: with them kept, <TxSts>RJ<!-- x -->CT</TxSts> passes the schema as "RJCT" but .text is "RJ".
    return _safe_parser(remove_comments=True, remove_pis=True)


def without_values(error: str) -> str:
    """Schema errors quote the failing value (an IBAN, a name, whatever a sender typed): drop it."""
    error = re.sub(r"The value '[^']*'", "The value", error)
    return re.sub(
        r"(Element '[^']*'): '[^']*' is not a valid value", r"\1: the value is not a valid value", error
    )


def validate(xml: bytes) -> list[str]:
    """Schema errors in a pacs.008 as readable strings; an empty list means valid. Never raises."""
    return _schema_errors(xml, _schema(), _safe_parser())


def _schema_errors(xml: bytes, schema: etree.XMLSchema, parser: etree.XMLParser) -> list[str]:
    try:
        document = etree.fromstring(xml, parser)
    except etree.XMLSyntaxError as exc:
        return [f"not well-formed XML: {exc}"]
    # Payment messages never need a DOCTYPE; refusing one blocks entity tricks (XXE, billion laughs).
    if document.getroottree().docinfo.doctype:
        return ["DOCTYPE is not allowed in payment messages"]
    try:
        if schema.validate(document):
            return []
    except etree.XMLSchemaValidateError as exc:
        return [f"schema validation failed: {exc}"]
    return [f"line {e.line}: {e.message}" for e in schema.error_log]


class MessageInvalid(Exception):
    """An incoming message that must not be trusted. `code` is for the API answer, `detail` for staff."""

    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code, self.detail = code, detail


@dataclass(frozen=True)
class StatusReport:
    """What NovaBank reads from a pacs.002, and nothing else."""

    msg_id: str
    created_at: datetime
    original_msg_id: str | None
    original_msg_name: str | None
    end_to_end_id: str | None
    uetr: uuid.UUID
    tx_status: str
    reason_code: str  # "" when none was given


def parse_pacs002(xml: bytes) -> StatusReport:
    """Read one status for one payment. Raises MessageInvalid for anything else, before any of it is used."""
    if not isinstance(xml, bytes):  # a str has no byte size and may contradict its encoding declaration
        raise MessageInvalid("message_invalid", "A message must be bytes.")
    if len(xml) > MAX_INBOUND_BYTES:
        raise MessageInvalid("too_large", f"Messages are limited to {MAX_INBOUND_BYTES} bytes.")
    if errors := _schema_errors(xml, _pacs002_schema(), _inbound_parser()):
        # Capped: syntax errors can repeat tag names the sender chose.
        raise MessageInvalid("message_invalid", "; ".join(without_values(error) for error in errors)[:500])

    document = etree.fromstring(xml, _inbound_parser())
    namespaces = {"p": PACS002_NAMESPACE}

    def text(path: str) -> str | None:
        return document.findtext(f"p:FIToFIPmtStsRpt/{path}", namespaces=namespaces)

    report = StatusReport(
        msg_id=text("p:GrpHdr/p:MsgId"),
        created_at=_aware(text("p:GrpHdr/p:CreDtTm")),
        original_msg_id=text("p:OrgnlGrpInfAndSts/p:OrgnlMsgId"),
        original_msg_name=text("p:OrgnlGrpInfAndSts/p:OrgnlMsgNmId"),
        end_to_end_id=text("p:TxInfAndSts/p:OrgnlEndToEndId"),
        uetr=uuid.UUID(text("p:TxInfAndSts/p:OrgnlUETR")),
        tx_status=text("p:TxInfAndSts/p:TxSts"),
        reason_code=text("p:TxInfAndSts/p:StsRsnInf/p:Rsn/p:Cd") or "",
    )
    if report.tx_status == "RJCT" and not report.reason_code:
        raise MessageInvalid("message_invalid", "A rejection (RJCT) must give a reason code.")
    return report


def _aware(value: str) -> datetime:
    """xs:dateTime allows what Python can't hold (hour 24, year 10000) and times without a zone."""
    try:
        moment = datetime.fromisoformat(value)
        if moment.tzinfo is None:
            raise ValueError("no time zone")
        moment.astimezone(UTC)  # year 1 at +14:00 is before year 1 in UTC
    except (ValueError, OverflowError) as exc:
        raise MessageInvalid(
            "message_invalid", f"CreDtTm is not a usable date-time with a zone: {exc}."
        ) from exc
    return moment


def build_pacs002(sent, *, msg_id: str, created_at: datetime, status: str, reason: str = "") -> bytes:
    """The other bank's answer to the pacs.008 of `sent` (anything with a reference and a uetr)."""

    def sub(parent, tag, value=None):
        return _sub(parent, tag, value, namespace=PACS002_NAMESPACE)

    document = etree.Element(f"{{{PACS002_NAMESPACE}}}Document", nsmap={None: PACS002_NAMESPACE})
    report = sub(document, "FIToFIPmtStsRpt")
    header = sub(report, "GrpHdr")
    sub(header, "MsgId", msg_id)
    sub(header, "CreDtTm", created_at.isoformat(timespec="seconds"))
    original = sub(report, "OrgnlGrpInfAndSts")
    sub(original, "OrgnlMsgId", f"MSG-{sent.reference}")
    sub(original, "OrgnlMsgNmId", PACS008_NAME)
    tx = sub(report, "TxInfAndSts")
    sub(tx, "OrgnlEndToEndId", sent.reference)
    sub(tx, "OrgnlUETR", str(sent.uetr))
    sub(tx, "TxSts", status)
    if reason:
        sub(sub(sub(tx, "StsRsnInf"), "Rsn"), "Cd", reason)
    return etree.tostring(document, xml_declaration=True, encoding="UTF-8", pretty_print=True)
