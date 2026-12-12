"""One-time passwords: for adding a beneficiary (policy: "Adding a beneficiary requires OTP confirmation")
and for changing the daily limit (F5, "OTP always").

A code is hashed together with its subject: a payee's id, or "limit:<id>" for a limit change. So a code
for one purpose never works for the other (BR-511), and payee codes hashed before 1.4.0 still match.
"""

import hashlib
import hmac
import secrets

from django.conf import settings
from django.core.mail import send_mail


def new_code() -> str:
    return f"{secrets.randbelow(10**6):06d}"  # secrets, not random: an OTP must be unpredictable


def hash_code(subject: int | str, code: str) -> str:
    """Stored instead of the code itself, so a database leak doesn't reveal live OTPs."""
    message = f"{subject}:{code}".encode()
    return hmac.new(settings.SECRET_KEY.encode(), message, hashlib.sha256).hexdigest()


def matches(subject: int | str, code: str, stored_hash: str) -> bool:
    return hmac.compare_digest(hash_code(subject, code), stored_hash)  # constant time


def limit_subject(change_id: int) -> str:
    return f"limit:{change_id}"


def send(email: str, beneficiary_name: str, code: str) -> None:
    minutes = settings.NOVABANK["OTP_MINUTES"]
    send_mail(
        subject="NovaBank: confirm your new beneficiary",
        message=(
            f"Your code to add {beneficiary_name} is {code}. It expires in {minutes} minutes.\n"
            "NovaBank will never ask for this code by phone."
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[email],
    )


def send_limit_code(email: str, amount, code: str) -> None:
    minutes = settings.NOVABANK["OTP_MINUTES"]
    send_mail(
        subject="NovaBank: confirm your daily limit change",
        message=(
            f"Your code to change your daily limit to AED {amount:,.2f} is {code}. "
            f"It expires in {minutes} minutes.\n"
            "NovaBank will never ask for this code by phone.\n"
            "Not you? Call 800-NOVA."
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[email],
    )
