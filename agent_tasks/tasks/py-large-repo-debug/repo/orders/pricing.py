"""Order quote calculation: subtotal, stacked discounts and tax."""
from __future__ import annotations
from dataclasses import dataclass
from .catalog import Catalog
from .discounts import stack_discounts
from .tax import TaxPolicy


@dataclass(frozen=True)
class Quote:
    subtotal_cents: int
    discounted_cents: int
    tax_cents: int
    total_cents: int


def quote_order(items, catalog: Catalog, discounts=(), tax: TaxPolicy | None = None) -> Quote:
    """items: iterable of (sku, quantity)."""
    subtotal = 0
    for sku, quantity in items:
        if quantity <= 0:
            raise ValueError(f"quantity for {sku} must be positive")
        product = catalog.get(sku)
        if quantity > product.stock:
            raise ValueError(f"only {product.stock} of {sku} in stock")
        subtotal += product.price_cents * quantity
    discounted = stack_discounts(subtotal, discounts)
    policy = tax or TaxPolicy(0.0)
    return Quote(subtotal, discounted, policy.tax_cents(discounted),
                 policy.total_cents(discounted))
