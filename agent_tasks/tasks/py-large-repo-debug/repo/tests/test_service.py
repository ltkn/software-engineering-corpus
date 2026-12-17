from orders.discounts import FixedDiscount, PercentageDiscount
from orders.repository import OrderRepository
from orders.service import OrderService
from orders.tax import TaxPolicy
from orders.tests_helper import sample_catalog


def test_checkout_persists_quote():
    repo = OrderRepository()
    svc = OrderService(sample_catalog(), repo)
    order = svc.checkout([("A", 1)], [PercentageDiscount(10), FixedDiscount(100)], TaxPolicy(20))
    assert order["id"] == 1 and order["total_cents"] == 960
    assert repo.get(1) == order


def test_checkout_returns_saved_order():
    svc = OrderService(sample_catalog(), OrderRepository())
    o = svc.checkout([("B", 2)], [], TaxPolicy(0))
    assert o["subtotal_cents"] == 500 and o["total_cents"] == 500
