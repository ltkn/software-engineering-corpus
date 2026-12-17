from orders.discounts import FixedDiscount, PercentageDiscount
from orders.pricing import quote_order
from orders.tax import TaxPolicy
from orders.tests_helper import sample_catalog


def test_quote_applies_discounts_before_tax():
    q = quote_order([("A", 1)], sample_catalog(),
                    [PercentageDiscount(10), FixedDiscount(100)], TaxPolicy(20))
    assert (q.subtotal_cents, q.discounted_cents, q.tax_cents, q.total_cents) == (1000, 800, 160, 960)


def test_quantity_is_multiplied():
    q = quote_order([("B", 2)], sample_catalog(), [], TaxPolicy(10))
    assert (q.subtotal_cents, q.total_cents) == (500, 550)


def test_in_stock_validation():
    try:
        quote_order([("C", 1)], sample_catalog())
    except ValueError as e:
        assert "in stock" in str(e)
    else:
        raise AssertionError("out-of-stock item was accepted")
