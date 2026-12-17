"""Integer-cent money helpers. Amounts are stored as cents to avoid float drift."""
from __future__ import annotations


def cents(amount) -> int:
    return int(round(float(amount) * 100))


def dollars(value: int) -> float:
    return round(value / 100.0, 2)


def clamp_non_negative(value: int) -> int:
    return max(0, value)
