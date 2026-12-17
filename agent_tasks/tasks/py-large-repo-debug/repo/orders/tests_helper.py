"""Helpers shared by the tests."""
from __future__ import annotations
from .catalog import Catalog, Product


def sample_catalog() -> Catalog:
    return Catalog([
        Product("A", "Alpha", 1000, 5),
        Product("B", "Beta", 250, 10),
        Product("C", "Gamma", 500, 0),
    ])
