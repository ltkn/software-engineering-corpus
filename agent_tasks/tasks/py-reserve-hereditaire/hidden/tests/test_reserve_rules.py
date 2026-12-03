from datetime import date
from decimal import Decimal as D

from reserve import Bequest, Estate, Gift, compute


def test_legs_reduit_avant_la_donation():
    # Donation hors part de 2009 à un ami, legs à une association : le legs, imputé en dernier,
    # est réduit le premier (article 923) ; la donation reste entière.
    r = compute(Estate(assets=D("100000"), debts=D("0"), children=1,
                       gifts=(Gift("ami", D("50000"), date(2009, 3, 1)),),
                       bequests=(Bequest("association", D("40000")),)))
    assert r.available == D("75000.00")
    assert r.reductions == {"legs:association": D("15000.00")}


def test_legs_reduits_au_marc_le_franc():
    # Quotité disponible 50 000 (un enfant, masse 100 000), legs 60 000 et 20 000 : 30 000 à réduire,
    # répartis 3/4 et 1/4.
    r = compute(Estate(assets=D("100000"), debts=D("0"), children=1,
                       bequests=(Bequest("A", D("60000")), Bequest("B", D("20000")))))
    assert r.reductions == {"legs:A": D("22500.00"), "legs:B": D("7500.00")}


def test_donations_reduites_de_la_plus_recente_a_la_plus_ancienne_apres_les_legs():
    # Masse 200 000, trois enfants : réserve 150 000, quotité disponible 50 000.
    # Imputé : don 2005 30 000, don 2015 40 000, legs 10 000 -> 30 000 de trop :
    # le legs perd 10 000, puis le don de 2015 perd 20 000 ; le don de 2005 est intact.
    r = compute(Estate(assets=D("130000"), debts=D("0"), children=3,
                       gifts=(Gift("X", D("40000"), date(2015, 6, 1)), Gift("Y", D("30000"), date(2005, 1, 9))),
                       bequests=(Bequest("Z", D("10000")),)))
    assert (r.reserve, r.available) == (D("150000.00"), D("50000.00"))
    assert r.reductions == {"legs:Z": D("10000.00"), "don:X:2015-06-01": D("20000.00")}


def test_avancement_de_part_sur_la_reserve_du_donataire_d_abord():
    # Masse 300 000, deux enfants : réserve 200 000, part individuelle 100 000, quotité 100 000.
    # Don en avancement de part à l'aîné : 140 000 -> 100 000 sur sa réserve, 40 000 sur la quotité.
    # Legs de 70 000 à un tiers : 110 000 sur la quotité, 10 000 de trop, pris sur le legs seul.
    r = compute(Estate(assets=D("160000"), debts=D("0"), children=2,
                       gifts=(Gift("aîné", D("140000"), date(2012, 4, 4), kind="avancement"),),
                       bequests=(Bequest("tiers", D("70000")),)))
    assert r.available == D("100000.00")
    assert r.reductions == {"legs:tiers": D("10000.00")}


def test_avancement_de_part_qui_tient_dans_la_reserve_ne_coute_rien_a_la_quotite():
    r = compute(Estate(assets=D("100000"), debts=D("0"), children=2,
                       gifts=(Gift("cadette", D("50000"), date(2020, 1, 1), kind="avancement"),),
                       bequests=(Bequest("amie", D("50000")),)))
    # masse 150 000, quotité 50 000 : le legs y tient tout entier.
    assert r.reductions == {}


def test_dettes_superieures_aux_biens_n_entament_pas_les_donations():
    r = compute(Estate(assets=D("20000"), debts=D("50000"), children=1,
                       gifts=(Gift("ami", D("80000"), date(2018, 2, 2)),)))
    # biens existants nets : zéro ; masse 80 000 ; quotité 40 000 ; don réduit de 40 000.
    assert (r.mass, r.available) == (D("80000.00"), D("40000.00"))
    assert r.reductions == {"don:ami:2018-02-02": D("40000.00")}


def test_conjoint_seul_reservataire_sans_descendant():
    r = compute(Estate(assets=D("400000"), debts=D("0"), children=0, spouse=True,
                       bequests=(Bequest("neveu", D("400000")),)))
    assert (r.reserve, r.available) == (D("100000.00"), D("300000.00"))
    assert r.reductions == {"legs:neveu": D("100000.00")}


def test_sans_reservataire_tout_est_disponible():
    r = compute(Estate(assets=D("90000"), debts=D("10000"), children=0,
                       bequests=(Bequest("fondation", D("80000")),)))
    assert (r.reserve, r.available, r.reductions) == (D("0.00"), D("80000.00"), {})


def test_arrondi_au_centime_a_la_fin_seulement():
    # Trois legs égaux réduits d'un total de 100 : 33,33 chacun, sans dérive d'arrondi en cours de calcul.
    r = compute(Estate(assets=D("300"), debts=D("0"), children=1,
                       bequests=(Bequest("a", D("83.3333")), Bequest("b", D("83.3333")), Bequest("c", D("83.3334")))))
    assert r.available == D("150.00")
    assert r.reductions == {"legs:a": D("33.33"), "legs:b": D("33.33"), "legs:c": D("33.33")}
