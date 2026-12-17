"""Runtime settings for the checkout package."""
from __future__ import annotations
from dataclasses import dataclass


@dataclass
class Settings:
    tax_percent: float = 0.0
    max_items: int = 100
    currency: str = "USD"
