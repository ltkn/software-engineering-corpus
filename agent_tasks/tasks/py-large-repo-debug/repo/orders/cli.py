"""Tiny CLI for the checkout service (not imported by its tests)."""
from __future__ import annotations
import argparse
from .catalog import Catalog, Product
from .discounts import FixedDiscount, PercentageDiscount
from .repository import OrderRepository
from .service import OrderService
from .tax import TaxPolicy


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--sku", default="SKU-1")
    ap.add_argument("--price", type=int, default=1000)
    ap.add_argument("--quantity", type=int, default=1)
    args = ap.parse_args(argv)
    catalog = Catalog([Product(args.sku, "Demo", args.price, 10)])
    service = OrderService(catalog, OrderRepository())
    print(service.checkout([(args.sku, args.quantity)],
                           [PercentageDiscount(10), FixedDiscount(100)], TaxPolicy(20)))


if __name__ == "__main__":
    main()
