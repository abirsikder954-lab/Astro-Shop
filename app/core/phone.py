from __future__ import annotations

import re


_COUNTRY_PREFIXES = (
    ("+880", "Bangladesh"),
    ("+971", "United Arab Emirates"),
    ("+966", "Saudi Arabia"),
    ("+974", "Qatar"),
    ("+977", "Nepal"),
    ("+960", "Maldives"),
    ("+94", "Sri Lanka"),
    ("+92", "Pakistan"),
    ("+91", "India"),
    ("+86", "China"),
    ("+84", "Vietnam"),
    ("+66", "Thailand"),
    ("+65", "Singapore"),
    ("+63", "Philippines"),
    ("+62", "Indonesia"),
    ("+60", "Malaysia"),
    ("+49", "Germany"),
    ("+44", "United Kingdom"),
    ("+1", "United States / Canada"),
)


def normalize_phone_number(value: str | None) -> str:
    digits = re.sub(r"\D", "", value or "")
    return f"+{digits}" if digits else ""


def mask_phone_number(value: str | None) -> str:
    phone = normalize_phone_number(value)
    if not phone:
        return "Not provided"
    if len(phone) <= 7:
        return f"{'*' * max(3, len(phone) - 2)}{phone[-2:]}"
    prefix_length = 5 if len(phone) >= 10 else 3
    suffix_length = 4
    hidden_length = max(4, len(phone) - prefix_length - suffix_length)
    return f"{phone[:prefix_length]}{'*' * hidden_length}{phone[-suffix_length:]}"


def phone_country(value: str | None) -> str:
    phone = normalize_phone_number(value)
    for prefix, country in _COUNTRY_PREFIXES:
        if phone.startswith(prefix):
            return country
    return "Unknown"
