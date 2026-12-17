"""Checkout service: quote an order, then persist it."""
from __future__ import annotations
from .catalog import Catalog
from .pricing import quote_order
from .repository import OrderRepository
from .tax import TaxPolicy


class OrderService:
    def __init__(self, catalog: Catalog, repository: OrderRepository):
        self.catalog = catalog
        self.repository = repository

    def checkout(self, items, discounts=(), tax: TaxPolicy | None = None) -> dict:
        q = quote_order(items, self.catalog, discounts, tax)
        return self.repository.save({"items": list(items),
                                     "subtotal_cents": q.subtotal_cents,
                                     "discounted_cents": q.discounted_cents,
                                     "tax_cents": q.tax_cents,
                                     "total_cents": q.total_cents})
