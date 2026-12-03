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
    net = max(Fraction(estate.assets) - Fraction(estate.debts), Fraction(0))
    mass = net + sum((Fraction(g.value) for g in estate.gifts), Fraction(0))
    reserve = mass * reserve_rate(estate.children, estate.spouse)
    available = mass - reserve
    share = reserve / estate.children if estate.children else Fraction(0)

    # Imputation (article 919-1): an advancement on the donee's own reserve share first.
    on_available: list[tuple[str, Fraction, bool]] = []    # (key, amount on the available portion, is bequest)
    used_share: dict[str, Fraction] = {}
    for g in sorted(estate.gifts, key=lambda g: g.made_on):
        value = Fraction(g.value)
        if g.kind == "avancement" and estate.children:
            room = share - used_share.get(g.beneficiary, Fraction(0))
            on_share = min(value, max(room, Fraction(0)))
            used_share[g.beneficiary] = used_share.get(g.beneficiary, Fraction(0)) + on_share
            value -= on_share
        on_available.append((gift_key(g), value, False))
    for b in estate.bequests:
        on_available.append((f"legs:{b.beneficiary}", Fraction(b.value), True))

    excess = sum(v for _, v, _ in on_available) - available
    reductions: dict[str, Decimal] = {}
    if excess <= 0:
        return Result(cents(mass), cents(reserve), cents(available), reductions)

    # Bequests first, together and in proportion (articles 923 and 926).
    legs = [(k, v) for k, v, is_legs in on_available if is_legs and v > 0]
    total_legs = sum((v for _, v in legs), Fraction(0))
    if total_legs:
        cut = min(excess, total_legs)
        for k, v in legs:
            reductions[k] = cents(cut * v / total_legs)
        excess -= cut
    # Then gifts, the most recent first.
    for k, v, is_legs in reversed(on_available):
        if excess <= 0:
            break
        if is_legs or v <= 0:
            continue
        cut = min(v, excess)
        reductions[k] = cents(cut)
        excess -= cut
    return Result(cents(mass), cents(reserve), cents(available), reductions)
