"""Tax policy for an order."""
from __future__ import annotations
from dataclasses import dataclass


@dataclass(frozen=True)
class TaxPolicy:
    rate_percent: float
    inclusive: bool = False

    def tax_cents(self, amount: int) -> int:
        return int(round(amount * self.rate_percent / 100.0))

    def total_cents(self, amount: int) -> int:
        if self.inclusive:
            return amount
        return amount + self.tax_cents(amount)
