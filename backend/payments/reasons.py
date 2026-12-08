"""Why the other bank rejected a payment: the only place that knows ISO 20022 reason codes.

The cause is decided once, when the rejection arrives, and stored on the payment (`rejection_cause`).
Nothing reads this table again for an old payment, so changing it can't change an old payment's cause,
its fee result or what its customer was told. Codes are from the ISO 20022 External Code Sets (checked
against the 3Q2026 file on 2026-12-07); the grouping is the BA's table, approved 2026-12-03.
"""

from payments.models import Transfer

Cause = Transfer.Cause

# A bank, the network or NovaBank's own message failed: not the customer's fault.
SYSTEM_FAILURE = {
    "AB05", "AB06",  # timeout
    "AB07", "AB08",  # a bank is offline
    "AB09", "AB10",  # a bank's error
    "AG09",  # payment never received
    "AG10", "AG11",  # a bank is suspended
    "AG02", "FF01",  # wrong operation or message format
    "AM05",  # duplicate
    "AM23",  # settlement limit
    "DNOR",  # debtor bank not registered
    "BE04", "RC01",  # creditor address, bank identifier: NovaBank fills both in, not the customer
}  # fmt: skip

# The account or bank given can't take it, the payee's side, compliance, or no reason stated.
OTHER = {
    "AC01", "AC04", "AC06", "AG01", "CNOR",
    "MD07", "MS02",
    "RR01", "RR02", "RR03", "RR04",
    "MS03",
}  # fmt: skip

# The five things a customer can be told. Compliance codes (RR*) must never be told apart from MS03 or
# an unknown code: all three are "not_accepted".
SHOWN_FOR_CODE = {"AC01": "account_not_found", "AC04": "account_closed", "AC06": "account_blocked"}


def classify(code: str) -> str:
    if code in SYSTEM_FAILURE:
        return Cause.SYSTEM
    if code in OTHER:
        return Cause.OTHER
    return Cause.UNCLASSIFIED  # still refunded; staff review it


def customer_reason(cause: str, code: str) -> str:
    """What the customer is told, from the values stored with the rejection, not from today's table."""
    if cause == Cause.SYSTEM:
        return "technical_problem"
    if cause == Cause.OTHER:
        return SHOWN_FOR_CODE.get(code, "not_accepted")
    return "not_accepted"
