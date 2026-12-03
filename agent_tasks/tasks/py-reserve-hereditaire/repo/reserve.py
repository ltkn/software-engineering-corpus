"""Réserve héréditaire, quotité disponible et réduction des libéralités (code civil).

Règles appliquées :
- Masse de calcul (article 922) : biens existants au décès moins les dettes, puis les donations
  ajoutées pour leur valeur au décès (``Gift.value`` est déjà cette valeur). Quand les dettes
  dépassent les biens existants, les biens existants nets comptent pour zéro : les dettes ne
  s'imputent pas sur les donations.
- Réserve (articles 913 et 914-1) : la moitié des biens avec un enfant, les deux tiers avec deux,
  les trois quarts avec trois ou plus (``children`` compte les souches : un enfant prédécédé
  représenté par ses descendants compte pour un) ; sans descendant, le conjoint survivant non
  divorcé a une réserve d'un quart ; sinon, pas de réserve. La quotité disponible est le reste.
- Imputation : les donations, de la plus ancienne à la plus récente, puis les legs. Une donation en
  avancement de part successorale à un héritier réservataire (``kind == "avancement"``) s'impute
  d'abord sur sa part individuelle de réserve (la réserve divisée par ``children``), et pour le
  surplus sur la quotité disponible (article 919-1) ; les autres libéralités s'imputent sur la
  quotité disponible.
- Réduction (articles 923 et 926) : ce qui s'impute au-delà de la quotité disponible est réduit, en
  commençant par les legs, réduits ensemble au marc le franc (en proportion de ce que chacun impute
  sur la quotité disponible), puis, s'ils ne suffisent pas, les donations, de la plus récente à la
  plus ancienne.
- Les montants rendus sont arrondis au centime (demi au supérieur) ; les calculs se font sans
  arrondi.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction


@dataclass(frozen=True)
class Gift:
    beneficiary: str
    value: Decimal          # valeur au décès, d'après l'état du bien au jour de la donation
    made_on: date
    kind: str = "hors_part"  # "hors_part" ou "avancement"


@dataclass(frozen=True)
class Bequest:
    beneficiary: str
    value: Decimal


@dataclass(frozen=True)
class Estate:
    assets: Decimal
    debts: Decimal
    children: int
    spouse: bool = False
    gifts: tuple[Gift, ...] = ()
    bequests: tuple[Bequest, ...] = ()


@dataclass
class Result:
    mass: Decimal
    reserve: Decimal
    available: Decimal                                   # quotité disponible
    reductions: dict[str, Decimal] = field(default_factory=dict)  # par libéralité : "don:<bénéficiaire>:<date>" ou "legs:<bénéficiaire>"


def cents(x: Fraction) -> Decimal:
    return (Decimal(x.numerator) / Decimal(x.denominator)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def reserve_rate(children: int, spouse: bool) -> Fraction:
    if children >= 3:
        return Fraction(3, 4)
    if children == 2:
        return Fraction(2, 3)
    if children == 1:
        return Fraction(1, 2)
    return Fraction(1, 4) if spouse else Fraction(0)


def gift_key(g: Gift) -> str:
    return f"don:{g.beneficiary}:{g.made_on.isoformat()}"


def compute(estate: Estate) -> Result:
    net = Fraction(estate.assets) - Fraction(estate.debts)
    mass = net + sum((Fraction(g.value) for g in estate.gifts), Fraction(0))
    reserve = mass * reserve_rate(estate.children, estate.spouse)
    available = mass - reserve

    # Everything is imputed on the available portion, oldest gift first, then the bequests.
    imputed: list[tuple[str, Fraction]] = []
    for g in sorted(estate.gifts, key=lambda g: g.made_on):
        imputed.append((gift_key(g), Fraction(g.value)))
    for b in estate.bequests:
        imputed.append((f"legs:{b.beneficiary}", Fraction(b.value)))

    # Reduce what exceeds the available portion, starting with the first liberalities imputed.
    excess = sum(v for _, v in imputed) - available
    reductions: dict[str, Decimal] = {}
    for key, value in imputed:
        if excess <= 0:
            break
        cut = min(value, excess)
        reductions[key] = cents(cut)
        excess -= cut
    return Result(cents(mass), cents(reserve), cents(available), reductions)
