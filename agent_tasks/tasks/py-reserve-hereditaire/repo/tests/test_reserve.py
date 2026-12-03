from datetime import date
from decimal import Decimal as D

from reserve import Bequest, Estate, Gift, compute


def test_masse_reserve_et_quotite_avec_deux_enfants():
    r = compute(Estate(assets=D("180000"), debts=D("20000"), children=2,
                       gifts=(Gift("nièce", D("60000"), date(2019, 5, 2)),)))
    assert (r.mass, r.reserve, r.available) == (D("220000.00"), D("146666.67"), D("73333.33"))
    assert r.reductions == {}
