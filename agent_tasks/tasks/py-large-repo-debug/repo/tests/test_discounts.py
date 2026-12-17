from orders.discounts import FixedDiscount, PercentageDiscount, stack_discounts


def test_percentage_and_fixed_in_entered_order():
    assert stack_discounts(1000, [PercentageDiscount(10), FixedDiscount(100)]) == 800


def test_fixed_then_percentage():
    assert stack_discounts(1000, [FixedDiscount(100), PercentageDiscount(10)]) == 810


def test_fixed_never_goes_negative():
    assert stack_discounts(50, [FixedDiscount(100)]) == 0
