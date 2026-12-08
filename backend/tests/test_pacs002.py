"""ISO 20022 pacs.002: the other bank's answer. The reader accepts exactly one well-formed status for one
payment and refuses everything else before any of it is trusted."""

import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from payments.iso20022 import (
    MAX_INBOUND_BYTES,
    PACS002_NAMESPACE,
    MessageInvalid,
    build_pacs002,
    parse_pacs002,
)

DUBAI = ZoneInfo("Asia/Dubai")
UETR = uuid.UUID("3f2504e0-4f89-41d3-9a0c-0305e82c3301")
WHEN = datetime(2026, 12, 7, 11, 0, tzinfo=DUBAI)


class Sent:
    """What build_pacs002 needs from the original payment."""

    reference = "TRF261207AB12CD34"
    uetr = UETR


def answer(status="ACSC", reason="", msg_id="OTHR-20261207-0001") -> bytes:
    return build_pacs002(Sent(), msg_id=msg_id, created_at=WHEN, status=status, reason=reason)


def refused(xml: bytes) -> MessageInvalid:
    with pytest.raises(MessageInvalid) as caught:
        parse_pacs002(xml)
    return caught.value


# ---------- what is read ----------


def test_an_accepted_payment_is_read_back_exactly():
    report = parse_pacs002(answer())
    assert report.msg_id == "OTHR-20261207-0001" and report.created_at == WHEN
    assert (report.original_msg_id, report.original_msg_name) == ("MSG-TRF261207AB12CD34", "pacs.008.001.08")
    assert (report.end_to_end_id, report.uetr) == ("TRF261207AB12CD34", UETR)
    assert (report.tx_status, report.reason_code) == ("ACSC", "")


def test_a_rejection_is_read_with_its_reason():
    report = parse_pacs002(answer("RJCT", "AC04"))
    assert (report.tx_status, report.reason_code) == ("RJCT", "AC04")


def test_the_optional_original_ids_may_be_left_out():
    xml = answer().replace(b"<OrgnlEndToEndId>TRF261207AB12CD34</OrgnlEndToEndId>", b"")
    xml = xml.split(b"<OrgnlGrpInfAndSts>")[0] + xml.split(b"</OrgnlGrpInfAndSts>")[1]
    report = parse_pacs002(xml)
    assert (report.original_msg_id, report.original_msg_name, report.end_to_end_id) == (None, None, None)


def test_the_message_uses_the_pacs002_namespace_and_names():
    xml = answer("RJCT", "AC04").decode()
    assert f'xmlns="{PACS002_NAMESPACE}"' in xml
    for path in ["<FIToFIPmtStsRpt>", "<OrgnlUETR>", "<TxSts>RJCT</TxSts>", "<Rsn>", "<Cd>AC04</Cd>"]:
        assert path in xml


# ---------- what is refused ----------


def test_a_rejection_without_a_reason_is_refused():
    error = refused(answer("RJCT"))
    assert error.code == "message_invalid" and "reason" in error.detail


def test_a_second_transaction_in_one_message_is_refused():
    xml = answer()
    start, end = xml.index(b"<TxInfAndSts>"), xml.index(b"</TxInfAndSts>") + len(b"</TxInfAndSts>")
    assert refused(xml[:end] + xml[start:end] + xml[end:]).code == "message_invalid"


def test_a_doctype_is_refused():
    xml = answer().replace(b"<Document", b'<!DOCTYPE d [<!ENTITY x "RJCT">]><Document', 1)
    assert refused(xml).detail == "DOCTYPE is not allowed in payment messages"


def test_an_entity_cannot_smuggle_a_status():
    xml = answer().replace(b"<Document", b'<!DOCTYPE d [<!ENTITY x "RJCT">]><Document', 1)
    xml = xml.replace(b"<TxSts>ACSC</TxSts>", b"<TxSts>&x;</TxSts>")
    assert refused(xml).code == "message_invalid"


def test_a_comment_inside_the_status_is_ignored_on_both_sides_of_the_check():
    # Without remove_comments, `.text` reads only "RJ" while the schema saw "RJCT".
    xml = answer("RJCT", "AC04").replace(b"<TxSts>RJCT</TxSts>", b"<TxSts>RJ<!-- x -->CT</TxSts>")
    assert parse_pacs002(xml).tx_status == "RJCT"


def test_a_processing_instruction_is_ignored():
    xml = answer().replace(b"<TxSts>ACSC</TxSts>", b"<TxSts>AC<?pi x?>SC</TxSts>")
    assert parse_pacs002(xml).tx_status == "ACSC"


def test_a_message_over_64_kb_is_refused_before_parsing():
    xml = answer().replace(b"<Document", b"<!--" + b"x" * MAX_INBOUND_BYTES + b"--><Document", 1)
    assert refused(xml).code == "too_large"


@pytest.mark.parametrize(
    "bad",
    [
        b"not xml",
        b'<?xml version="1.0"?><Document xmlns="urn:iso:std:iso:20022:tech:xsd:pacs.008.001.08"/>',
        "UETR",
        "status-too-long",
        "unknown-element",
    ],
    ids=["not-xml", "a-pacs008", "no-uetr", "status-too-long", "unknown-element"],
)
def test_anything_outside_the_schema_is_refused(bad):
    xml = answer()
    if bad == "UETR":
        bad = xml.replace(f"<OrgnlUETR>{UETR}</OrgnlUETR>".encode(), b"")
    elif bad == "status-too-long":
        bad = xml.replace(b"<TxSts>ACSC</TxSts>", b"<TxSts>ACSCX</TxSts>")
    elif bad == "unknown-element":
        bad = xml.replace(b"<TxSts>", b"<Note>hi</Note><TxSts>")
    assert refused(bad).code == "message_invalid"


@pytest.mark.parametrize(
    "when",
    [
        "2026-12-07T24:00:00+04:00",
        "10000-01-01T00:00:00Z",
        "0001-01-01T00:00:00+14:00",
        "2026-12-07T11:00:00",
    ],
    ids=["hour-24", "five-digit-year", "before-year-1-in-utc", "no-time-zone"],
)
def test_a_creation_time_python_cannot_use_is_refused_not_raised(when):
    xml = answer().replace(b"2026-12-07T11:00:00+04:00", when.encode())
    assert refused(xml).code == "message_invalid"


@pytest.mark.parametrize(
    "change",
    [
        (b"<TxSts>RJCT</TxSts>", b"<TxSts>rjct</TxSts>"),
        (b"<Cd>AC04</Cd>", b"<Cd> </Cd>"),
        (b"<Cd>AC04</Cd>", b"<Cd> AC4</Cd>"),
    ],
    ids=["lower-case-status", "blank-reason", "padded-reason"],
)
def test_codes_are_upper_case_letters_and_digits_only(change):
    assert refused(answer("RJCT", "AC04").replace(*change)).code == "message_invalid"


@pytest.mark.parametrize(
    "msg_id", [b"OTHR-1 ", b"OTHR\n1", "ＯＴＨＲ-1".encode()], ids=["space", "line-break", "full-width"]
)
def test_a_message_id_is_printable_ascii_without_spaces(msg_id):
    xml = answer(msg_id="OTHR-1").replace(b"<MsgId>OTHR-1</MsgId>", b"<MsgId>" + msg_id + b"</MsgId>")
    assert refused(xml).code == "message_invalid"


def test_only_bytes_are_read():
    assert refused(answer().decode()).code == "message_invalid"


def test_a_refusal_does_not_repeat_the_value_sent():
    xml = answer().replace(b"<TxSts>ACSC</TxSts>", b"<TxSts>zq9w</TxSts>")
    assert "zq9w" not in refused(xml).detail


def test_a_refusal_does_not_repeat_a_bad_date_either():
    xml = answer().replace(b"2026-12-07T11:00:00+04:00", b"AE070331234567890123456")
    assert "AE070331234567890123456" not in refused(xml).detail
