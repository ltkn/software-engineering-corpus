import pytest

from airtime import airtime_ms


def test_sf7_payload_10_cr45():
    assert airtime_ms(7, 125, 1, 10) == pytest.approx(24.832, abs=1e-3)


def test_sf7_payload_10_cr48():
    assert airtime_ms(7, 125, 4, 10) == pytest.approx(37.12, abs=1e-3)


def test_sf12_uses_low_data_rate_optimisation():
    assert airtime_ms(12, 125, 1, 10) == pytest.approx(729.088, abs=1e-3)


def test_bad_settings_are_rejected():
    for args in ((13, 125, 1, 10), (4, 125, 1, 10), (7, 0, 1, 10),
                 (7, 125, 5, 10), (7, 125, 1, -1)):
        with pytest.raises(ValueError):
            airtime_ms(*args)
