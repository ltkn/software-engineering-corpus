"""Human-readable order formatting."""
from __future__ import annotations
from .money import dollars


def format_money(cents_value: int) -> str:
    return f"${dollars(cents_value):.2f}"


def format_quote(q) -> str:
    return (f"subtotal={format_money(q.subtotal_cents)} "
            f"discount={format_money(q.discounted_cents)} "
            f"tax={format_money(q.tax_cents)} total={format_money(q.total_cents)}")
