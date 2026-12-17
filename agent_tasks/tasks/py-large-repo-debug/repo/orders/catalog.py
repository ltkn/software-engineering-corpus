"""Product catalog: SKU, unit price and stock."""
from __future__ import annotations
from dataclasses import dataclass


@dataclass(frozen=True)
class Product:
    sku: str
    name: str
    price_cents: int
    stock: int = 0


class Catalog:
    def __init__(self, products=()):
        self._products = {p.sku: p for p in products}

    def get(self, sku: str) -> Product:
        if sku not in self._products:
            raise KeyError(f"unknown sku: {sku}")
        return self._products[sku]

    def all(self):
        return list(self._products.values())

    def add(self, product: Product) -> None:
        self._products[product.sku] = product
