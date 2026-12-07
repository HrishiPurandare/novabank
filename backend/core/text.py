"""One rule for text that may end up in a payment message or on one statement line."""

import unicodedata

from django.core.exceptions import ValidationError

# Refused: control characters (incl. tab and line breaks), invisible format characters (bidi overrides,
# zero-width spaces), lone surrogates, private-use and unassigned code points (incl. U+FFFE and U+FFFF,
# which XML 1.0 can't carry), line and paragraph separators.
# Letters in any script, `&`, `<` and quotes are fine.
REFUSED_CATEGORIES = {"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"}
# Format characters that Arabic and Persian writing needs: zero-width non-joiner and joiner.
ALLOWED_FORMAT = {"‌", "‍"}
MESSAGE = "Use letters, numbers and punctuation only, on one line."


def validate_single_line(value: str) -> None:
    if any(unicodedata.category(ch) in REFUSED_CATEGORIES and ch not in ALLOWED_FORMAT for ch in value):
        raise ValidationError(MESSAGE, code="invalid_characters")
