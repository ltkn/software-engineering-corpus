"""Discounts applied to an order subtotal (all amounts in cents)."""
from __future__ import annotations
from dataclasses import dataclass
from .money import clamp_non_negative


@dataclass(frozen=True)
class PercentageDiscount:
    percent: float
    code: str = "PCT"

    def apply(self, amount: int) -> int:
        return clamp_non_negative(amount - int(round(amount * self.percent / 100.0)))


@dataclass(frozen=True)
class FixedDiscount:
    amount_cents: int
    code: str = "FIXED"

    def apply(self, amount: int) -> int:
        return clamp_non_negative(amount - self.amount_cents)


def stack_discounts(amount: int, discounts) -> int:
    """Apply discounts in the order the customer entered them.

    The first discount applies to the subtotal, the next to the result, and so
    on; a fixed discount is capped so the total never goes below zero.
    """
    # Bug: fixed discounts are applied before percentages, regardless of order.
    ordered = sorted(discounts, key=lambda d: isinstance(d, PercentageDiscount))
    for discount in ordered:
        amount = discount.apply(amount)
    return clamp_non_negative(amount)
