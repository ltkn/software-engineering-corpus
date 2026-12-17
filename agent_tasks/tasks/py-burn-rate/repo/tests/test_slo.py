import pytest

from slo import burn_rate


def test_burn_rate_for_a_one_hour_window():
    # 99.9% over 30 days: 1 error in 10,000 within one hour burns 72x the budget
    assert burn_rate(1, 10000, 60, 0.999) == pytest.approx(72.0)


def test_a_quiet_window_does_not_burn():
    assert burn_rate(0, 10000, 60, 0.999) == 0.0
    assert burn_rate(0, 0, 60, 0.999) == 0.0


def test_a_shorter_window_burns_faster_for_the_same_ratio():
    assert burn_rate(1, 10000, 5, 0.999) > burn_rate(1, 10000, 60, 0.999)


def test_bad_inputs_are_rejected():
    for args in ((1, 2, 60, 1.0), (1, 2, 60, 0.0), (1, 2, 0, 0.999),
                 (2, 1, 60, 0.999), (-1, 2, 60, 0.999)):
        with pytest.raises(ValueError):
            burn_rate(*args)
