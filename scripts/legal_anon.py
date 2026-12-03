#!/usr/bin/env python3
"""legal_anon.py — replace the names of the professionals in French court decisions.

Published decisions are already pseudonymised for the parties ([X] [Y], X...), but lawyers, their
firms, judges, clerks, notaries and experts appear by name. Before a decision is used by the legal
group, every such name is replaced by an invented one, the same within a decision (so the analysis
still finds "Me Hugo LAMBERT" wherever the text names him), in the case the text used (LAMBERT,
Lambert). A decision where a name may have survived is dropped, not kept.

Names are found from the forms courts write them in:
  - after a title: Me, Mes, Maître(s), Monsieur, Madame, Mademoiselle, M., Mme, Mlle, Docteur, Dr,
    Professeur ("Me Odile BRASSENX-TREMOLAT", "Mme Rosalie Plantevigne", "Maître Claire DE LA VERNOUX");
  - after a role and a colon: "Président : ESCOFFRAY Ghislaine", "Greffier lors des débats : Mme Ondine TRUBLAC";
  - in a firm of lawyers or notaries: "SCP BRASSENX, QUINTARD & ASSOCIES", "AARPI VERNOUX-TRUBLAC",
    "SELAS FRESQUET AVOCATS".
Surnames are replaced wherever they occur in capitals; in other cases only where the lower-case
form is not an ordinary word of the decisions (so "Blanc" stays in "un chèque en blanc").

  python3 scripts/legal_anon.py ~/oqup/legal/decisions.jsonl [more.jsonl]   # rewrites in place
  python3 scripts/legal_anon.py --check ~/oqup/legal/decisions.jsonl        # count what it would drop

Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import unicodedata
from pathlib import Path

UP = "A-ZÀÂÄÇÉÈÊËÎÏÔÖÙÛÜŸÆŒ"
LOW = "a-zàâäçéèêëîïôöùûüÿæœ"
TITLE = r"(?:Me|Mes|Ma[îi]tres?|Monsieur|Madame|Mademoiselle|monsieur|madame|mademoiselle|M\.|Mr|Mme|Mlle|Docteur|Dr|Professeur|Pr)"
# Published texts sometimes lose their line breaks ("PrésidentMadame Catherine ..."): a title that starts
# with a capital may follow a lower-case letter directly.
GLUED_TITLE = r"(?:Monsieur|Madame|Mademoiselle|Mme|Mlle|Ma[îi]tre)"
ROLE = (r"(?:Assesseure?|Pr[ée]sidente?|Vice-pr[ée]sidente?|Premi[eè]re? vice-pr[ée]sidente?|Conseill[eè]re?|Greffi[eè]re?|"
        r"Magistrate?|Juge(?: de la mise en [ée]tat| commis| aux affaires familiales)?|Rapporteur)")
FIRM = r"(?:SCP|SELARL|SELAS|SELAFA|SELEURL|SELCA|AARPI|SPFPL|Cabinet|CABINET|[Aa]ssociation|ASSOCIATION)"
PARTICLE = r"(?:de|du|des|d'|d’|le|la|De|Du|Des|D'|D’|Le|La|DE|DU|DES|D'|D’|LE|LA|DA|DI|DOS|VAN|VON|Van|Von|da|di|dos|van|von)"
HY = r"(?: ?- ?|['’])"                                   # "Jean- Louis", "QUINTARD - TREMOLAT", "Anne -Odile"
WORD = rf"[{UP}][{UP}{LOW}]*(?:{HY}[{UP}{LOW}]+)*"
NAME = rf"(?:[{UP}]\.(?=\s)|{WORD}|{PARTICLE}\s+{WORD}|{PARTICLE}{WORD})"   # "Mme V. QUERBALEC": an initial first
TITLE_NAME = re.compile(rf"(?:\b{TITLE}|(?<=[{LOW}]){GLUED_TITLE})\s+((?:{NAME})(?:\s+(?:{NAME})){{0,5}})")
ROLE_NAME = re.compile(rf"\b{ROLE}[^:\n]{{0,30}}:\s*(?:{TITLE}\s+)?((?:{NAME})(?:\s+(?:{NAME})){{0,5}})")
FIRM_TOKEN = rf"(?:[{UP}]\.?\s+)?[{UP}][{UP}{LOW}'’-]*[{UP}{LOW}]"
FIRM_NAME = re.compile(rf"\b{FIRM}\s+((?:{FIRM_TOKEN}(?:\s*(?:,|&|-|ET|et)\s*|\s+)){{0,6}}{FIRM_TOKEN})")
# Words that follow a title or start a firm's name but are not names.
NOT_NAMES = {
    "LE", "LA", "LES", "DE", "DU", "DES", "ET", "AU", "AUX", "ASSOCIES", "ASSOCIÉS", "AVOCATS", "AVOCAT",
    "CONSEIL", "CONSEILS", "PARTNERS", "SCP", "SELARL", "SELAS", "AARPI", "CABINET", "SOCIETE", "SOCIÉTÉ",
    "NOTAIRES", "NOTAIRE", "HUISSIERS", "COMMISSAIRES", "JUSTICE", "LEX", "LAW", "JURIS", "GROUP", "GROUPE",
    "PROCUREUR", "PROCUREURE", "GENERAL", "GÉNÉRAL", "REPUBLIQUE", "RÉPUBLIQUE", "PRESIDENT", "PRÉSIDENT",
    "PRESIDENTE", "PRÉSIDENTE", "CONSEILLER", "CONSEILLERE", "CONSEILLÈRE", "GREFFIER", "GREFFIERE",
    "GREFFIÈRE", "JUGE", "MINISTERE", "MINISTÈRE", "PUBLIC", "FRANCE", "ETAT", "ÉTAT", "TRESOR", "TRÉSOR",
    "COUR", "TRIBUNAL", "BARREAU", "ORDRE", "BATONNIER", "BÂTONNIER", "MADAME", "MONSIEUR", "MAITRE", "MAÎTRE",
    "PREFET", "PRÉFET", "PREFETE", "DIRECTEUR", "DIRECTRICE", "MAIRE", "MINISTRE", "DOYEN", "RECTEUR",
    "COMMISSAIRE", "LIQUIDATEUR", "MANDATAIRE", "ADMINISTRATEUR", "CURATEUR", "TUTEUR", "DEFENSEUR",
    "PLACE", "PLACEE", "PLACÉE", "AVOCAT", "GENERALE", "GÉNÉRALE", "CHEF", "CHAMBRE", "REGION", "RÉGION",
    "ME", "MES", "MME", "MLLE", "MR", "VICE", "ASSESSEUR", "ASSESSEURE", "VAN", "VON", "DI", "DA", "DOS", "PREMIER", "PREMIERE", "PREMIÈRE", "SUBSTITUT", "AVOCATE",
}
FEMALE = ("Claire Julie Sophie Laure Élise Anne Marion Céline Hélène Agathe Isabelle Lucie Pauline Nathalie "
          "Sandrine Mélanie Aurore Delphine Margaux Bérénice Inès Solène Chloé Estelle Camille Valérie "
          "Sylvie Muriel Agnès Florence").split()
MALE = ("Hugo Thomas Antoine Nicolas Mathieu Julien Vincent Olivier Romain Guillaume Sébastien Damien "
        "Benoît Florian Jérôme Cédric Fabrice Xavier Lionel Gaël Rémi Yann Loïc Bruno Franck Thierry "
        "Hervé Gilles Patrice Denis").split()
FIRST_NAMES = FEMALE + MALE
# Male first names that end in -e, for guessing a gender where no title gives it.
MALE_E = {fold_ for fold_ in ("PIERRE", "PHILIPPE", "JEROME", "ANTOINE", "GUILLAUME", "REMI", "STEPHANE",
                              "MAXIME", "ALEXANDRE", "CHRISTOPHE", "JEAN-PIERRE", "JEAN-PHILIPPE", "GEORGE",
                              "SERGE", "HERVE", "THEOPHILE", "BAPTISTE", "JEAN-BAPTISTE", "EMMANUELLE_NOT",
                              "ANDRE", "RENE", "AIME", "ETIENNE", "JOSE", "MOISE")}
SURNAMES = ("LAMBERT VIDAL ROUSSEL FAURE GIRAUD MERCIER BONNET FONTAINE CHEVALIER ROBIN MASSON SAUVAGE "
            "MARCHAND DUVAL DENIS BRUN GAUTHIER PERRIN MOULIN LEFEBVRE GARNIER RENAUD COLIN AUBERT "
            "BARBIER ARNAUD ROCHE CARON PICARD HUBERT LEMAIRE ROYER BRETON COUSIN LACROIX OLLIVIER "
            "BENOIT PRÉVOST CHARPENTIER BAILLY HERVÉ MAILLARD LEBRUN TESSIER JACOB MARTY BOYER GUÉRIN "
            "RIVIÈRE DELORME COSTE VALLÉE FERRAND BESSON PONS TISSOT CORDIER").split()


def fold(s: str) -> str:
    return unicodedata.normalize("NFD", s).encode("ascii", "ignore").decode().upper()


def is_first_name(token: str) -> bool:
    """A word in title case ("Roselyne", "Anne-lise"): a first name when it stands beside a surname."""
    return bool(re.fullmatch(rf"[{UP}][{LOW}]+(?:{HY}[{UP}{LOW}][{LOW}]+)*", token))


def name_tokens(span: str) -> list[str]:
    toks = re.findall(rf"[{UP}{LOW}]+(?:{HY}[{UP}{LOW}]+)*", span)
    return [t for t in toks if fold(t) not in NOT_NAMES and not re.fullmatch(PARTICLE, t) and len(t) >= 2]


FUNCTION_WORDS = {"EN", "AU", "AUX", "OU", "ET", "DE", "DU", "DES", "LE", "LA", "LES", "UN", "UNE", "MA", "MON",
                  "SA", "SON", "SES", "PAR", "POUR", "SUR", "SUIVANT", "VU", "ART"}
FEMALE_TITLE = re.compile(r"^(?:[Mm]adame|[Mm]ademoiselle|Mme|Mlle)\b")
MALE_TITLE = re.compile(r"^(?:[Mm]onsieur|M\.|Mr)\s")


def find_names(text: str, genders: dict[str, str] | None = None) -> tuple[set[str], set[str]]:
    """(surnames, first names) of the professionals the text names, as written (case kept). With
    ``genders``, records "f" or "m" for first names a title genders ("Madame Rosalie PLANTEVIGNE")."""
    surnames, firsts, firm_words = set(), set(), set()
    spans = []
    for rx in (TITLE_NAME, ROLE_NAME):
        for m in rx.finditer(text):
            g = "f" if FEMALE_TITLE.match(m.group(0)) else "m" if MALE_TITLE.match(m.group(0)) else None
            spans.append((m.group(1), g))
    for span, g in spans:
        toks = name_tokens(span)
        if not toks:
            continue
        upper = [t for t in toks if t == t.upper()]
        for t in toks:
            if t == t.upper():
                surnames.add(t)
            elif len(toks) >= 2 and t is toks[-1] and not upper:
                surnames.add(t)              # "Rosalie Plantevigne": the last word is the surname
            else:
                firsts.add(t)                # "Rosalie PLANTEVIGNE": Rosalie is a first name
                if genders is not None and g:
                    genders.setdefault(t, g)
    for m in FIRM_NAME.finditer(text):
        for t in name_tokens(m.group(1)):
            firm_words.add(t)                # a firm of lawyers is named after them, in any case
    # "X..." pseudonyms and single letters are the court's own occultation, not names.
    surnames = {s for s in surnames if len(s.strip(".")) >= 2 and not re.fullmatch(r"[A-Z]\.*", s)}
    firsts = {f for f in firsts if is_first_name(f)}
    if genders is not None:
        genders["__firm__"] = "|".join(sorted(firm_words))
    return surnames | firm_words, firsts


# The check's own, looser reading: any capitalised word after a title, a role or a firm.
SCAN = re.compile(rf"(?:{TITLE}|{ROLE}|{FIRM}|Avocat|avocat|Notaire|notaire|Expert|expert)\s*:?\s*"
                  rf"((?:(?:[{UP}]\.\s*)?[{UP}][{UP}{LOW}'’-]+\s?-?\s*){{1,4}})")


def unglue(text: str) -> str:
    """Put back the spaces some published texts lost between words: "PrésidentMadame Catherine",
    "AubinKERMADEC", "QUINTARDMadame". URLs are lower case and stay as they are."""
    text = re.sub(rf"(?<=[{UP}])_(?=[{UP}])", "-", text)        # "SCP DUPONT_MARTIN"
    # A first name typed in lower case between a title and a surname in capitals: "Me jessica DUPONT",
    # "Me Jean louis DUPONT". Capitalised, so the name reads as one.
    cap = lambda m: m.group(1) + m.group(2).capitalize()
    text = re.sub(rf"(\b{TITLE}[ \t]+)([{LOW}]{{3,}})(?=[ \t]+(?:[{UP}][{LOW}]+[ \t]+)?[{UP}]{{2,}})", cap, text)
    text = re.sub(rf"(\b{TITLE}[ \t]+[{UP}][{LOW}]+(?:-[{UP}{LOW}][{LOW}]+)*[ \t]+)([{LOW}]{{3,}})(?=[ \t]+[{UP}]{{2,}})",
                  lambda m: m.group(1) + m.group(2).capitalize() if m.group(2) not in ("des", "dos") else m.group(0), text)
    text = re.sub(rf"(?<=[{LOW}])(?=[{UP}])", " ", text)
    return re.sub(rf"(?<=[{UP}]{{2}})(?=[{UP}][{LOW}]{{2}})", " ", text)


KNOWN_FIRST = re.compile(rf"(?:\b{TITLE}|(?<=[{LOW}]){GLUED_TITLE})[ \t]+([{UP}][{LOW}]+(?:[-'’ ]+[{UP}{LOW}][{LOW}]+)*)"
                         rf"[ \t]+(?:{PARTICLE}[ \t]*)?[{UP}]{{2,}}(?![{LOW}])")


def known_first_names(texts) -> set[str]:
    """Folded words seen as first names: between a title and a surname in capitals ("Me Marie-Laure
    DUPONT"). Such a word is replaced wherever it stands as a name, even if it is also a word."""
    seen: dict[str, int] = {}
    for t in texts:
        for m in KNOWN_FIRST.finditer(unglue(t)):
            for p in re.split(r"[-'’ ]+", m.group(1)):
                if len(p) >= 3:
                    seen[fold(p)] = seen.get(fold(p), 0) + 1
    return {f for f, c in seen.items() if c >= 2 and f not in NOT_NAMES}


def common_words(texts) -> set[str]:
    """Ordinary words: lower-case words found in at least 1% of the decisions (3 at least). A
    surname spelled like one is not replaced in title case outside capitals ("Blanc" vs "blanc"),
    while a name a clerk once typed in lower case does not count as a word."""
    df: dict[str, int] = {}
    n = 0
    for t in texts:
        n += 1
        for w in set(re.findall(rf"(?<![{UP}{LOW}])[{LOW}]{{3,}}(?![{UP}{LOW}])", t)):
            df[w] = df.get(w, 0) + 1
    need = max(3, n // 100)
    return {w for w, c in df.items() if c >= need}


def _pick(pool: list[str], seed: str, taken: set[str]) -> str:
    h = int.from_bytes(hashlib.sha256(seed.encode()).digest()[:8], "big")
    for i in range(len(pool)):
        cand = pool[(h + i) % len(pool)]
        if cand not in taken:
            return cand
    return pool[h % len(pool)] + "-" + pool[(h // 7) % len(pool)]


def _case_like(fake: str, original: str) -> str:
    return fake.upper() if original == original.upper() else fake.capitalize() if "-" not in fake else \
        "-".join(p.capitalize() for p in fake.split("-"))


def guess_gender(first: str, genders: dict[str, str]) -> str:
    if first in genders:
        return genders[first]
    f = fold(first).split("-")[0]
    if f in MALE_E or f in {"LUCA", "NICOLA", "ANDREA", "JOSHUA", "MATTIA", "ELIA"}:
        return "m"
    return "f" if f.endswith(("E", "A")) else "m"


BAR_PLACE = re.compile(rf"\b(?:barreau|BARREAU|tribunal judiciaire|TRIBUNAL JUDICIAIRE|cour d'appel|COUR D'APPEL)"
                       rf"[ \t]+(?:de[ \t]+|d'|d’|du[ \t]+|DE[ \t]+|D'|D’|DU[ \t]+)"
                       rf"([{UP}][{UP}{LOW}]*(?:[-'’][{UP}{LOW}]+)*"
                       rf"(?:[ \t](?:EN|en|SUR|sur|LES|les)[ \t][{UP}][{UP}{LOW}]*(?:[-'’][{UP}{LOW}]+)*)?)")


def place_words(texts) -> set[str]:
    """Folded words of bar and court seats ("AIX-EN-PROVENCE", "Draguignan"): never names, so a firm
    called after its city keeps the city, and the bar the analysis extracts stays true."""
    out = {"AIX", "EN", "PROVENCE", "MARSEILLE", "NICE", "TOULON", "GRASSE", "DRAGUIGNAN", "TARASCON",
           "DIGNE", "BAINS", "PARIS", "LYON", "AVIGNON", "NIMES", "MONTPELLIER", "CARPENTRAS", "BASTIA", "AJACCIO"}
    firsts = set()
    for t in texts:
        for m in BAR_PLACE.finditer(t):
            out.update(fold(w) for w in re.split(r"[\s'’-]+", m.group(1)) if len(w) >= 2)
        firsts.update(fold(p) for f in find_names(t)[1] for p in re.split(r"[-'’]", f))
    return out - firsts


def _parts(name: str) -> list[str]:
    return [p for p in (x.strip() for x in re.split(r"[-'’\s]+", name)) if len(p) >= 2]


def anonymise(text: str, key: str, common: set[str], places: set[str] = frozenset(),
              known_firsts: set[str] = frozenset()) -> tuple[str | None, dict[str, str]]:
    """(anonymised text, {original part: fake}), or (None, {"reason": why}) when a name may have survived.
    Names are replaced part by part ("Jean-Marie", "BRASSENX-TREMOLAT"), each part the same way wherever
    it occurs, so compound names and their halves stay consistent."""
    text = unglue(text)
    genders: dict[str, str] = {}
    surnames, firsts = find_names(text, genders)
    def ordinary(p: str) -> bool:           # "EN", "AU": function words, never names ("CAS" may be one)
        return fold(p) in FUNCTION_WORDS
    firm = {fold(p) for w in genders.pop("__firm__", "").split("|") if w for p in _parts(w)}
    in_spans = {fold(p) for s in surnames for p in _parts(s)} - firm
    # A word of a firm's name may be its city ("SELARL LX AIX EN PROVENCE"); a name after a title is a
    # name even when spelled like a city ("Mme Sidonie NICE"): seats are protected where they stand.
    sur_parts = {fold(p) for s in surnames for p in _parts(s)
                 if fold(p) not in NOT_NAMES and not ordinary(p)
                 and (fold(p) in in_spans or fold(p) not in places)}
    first_parts: dict[str, str] = {}                  # folded part -> gender
    for fn in firsts:
        for p in _parts(fn):
            f = fold(p)
            if (f not in sur_parts and f not in NOT_NAMES and (f not in places or f in known_firsts)
                    and not ordinary(p) and len(p) >= 3):
                first_parts.setdefault(f, guess_gender(fn, genders))
    originals = sur_parts | set(first_parts)
    # Fakes never reuse a name of this decision, so a fake cannot be mistaken for a survivor.
    sur_pool = [x for x in SURNAMES if fold(x) not in originals]
    fem_pool = [x for x in FEMALE if fold(x) not in originals]
    male_pool = [x for x in MALE if fold(x) not in originals]
    mapping: dict[str, str] = {}
    taken: set[str] = set()
    for f in sorted(sur_parts):
        mapping[f] = _pick(sur_pool, f"{key}|s|{f}", taken)
        taken.add(mapping[f])
    for f, g in sorted(first_parts.items()):
        mapping[f] = _pick(fem_pool if g == "f" else male_pool, f"{key}|f|{f}", taken)
        taken.add(mapping[f])

    word = re.compile(rf"(?<![{UP}{LOW}])[{UP}{LOW}]+(?![{UP}{LOW}])")

    seats = [m.span(1) for m in BAR_PLACE.finditer(text)]   # "barreau d'AIX-EN-PROVENCE" stays

    def swap(m: re.Match) -> str:
        w = m.group(0)
        f = fold(w)
        if f not in mapping or any(a <= m.start() < b for a, b in seats):
            return w
        if w == w.upper() and len(w) >= 2:
            return mapping[f].upper()
        if w[0].isupper() and (w.lower() not in common or f in known_firsts):
            return _case_like(mapping[f], w)
        if w[0].islower() and (w.lower() not in common or ((f in first_parts or f in known_firsts)
                                                            and m.start() > 0 and text[m.start() - 1] in "-'’")):
            return mapping[f].lower()                 # "Jean-françois", "Olivier-philippe"
        return w
    out = word.sub(swap, text)
    # A first name that is also a word ("Claire", "Rose") only where it stands as a name: after a
    # title, or before a surname in capitals.
    for f in first_parts:
        for w in {x for x in word.findall(out) if fold(x) == f and x[0].isupper() and x.lower() in common}:
            # after the surname too: "Me GIRAUD Philippe"
            out = re.sub(rf"(?<=[{UP}]{{2}}[ \t]){re.escape(w)}(?![{UP}{LOW}])", _case_like(mapping[f], w), out)
            fake = _case_like(mapping[f], w)
            out = re.sub(rf"(?<![{UP}{LOW}]){re.escape(w)}(?=[ \t]*-?[ \t]*[{UP}]{{2,}}(?![{LOW}]))", fake, out)
            out = re.sub(rf"((?:{TITLE}|{GLUED_TITLE})[ \t]+){re.escape(w)}(?![{UP}{LOW}])", rf"\g<1>{fake}", out)

    # Check: nothing of the originals left in capitals or as a name, and every name after a title,
    # a role or in a firm is one of the fakes (or an ordinary word).
    fakes = {fold(x) for x in SURNAMES + FIRST_NAMES}
    out_seats = [m.span(1) for m in BAR_PLACE.finditer(out)]
    for m in word.finditer(out):
        w = m.group(0)
        f = fold(w)
        if any(a <= m.start() < b for a, b in out_seats):
            continue
        if f in originals and f not in fakes and (w == w.upper() and len(w) >= 2 or w.lower() not in common
                                                  or (f in known_firsts and w[0].isupper())):
            return None, {"reason": f"name left: {w}"}
    left_s, left_f = find_names(out)
    left_s |= {m.group(1).strip() for m in SCAN.finditer(out)}
    for name in left_s | left_f:
        for p in _parts(name):
            if fold(p) in places or fold(p) in fakes or fold(p) in NOT_NAMES or ordinary(p) or len(p) <= 2:
                continue
            if p.lower() in common and fold(p) not in originals:
                continue                         # "NOM DES PARTIES", "Vu": ordinary words, never names here
            if p == p.upper() or p.lower() not in common:
                return None, {"reason": f"unknown name after a title: {name}"}
    return out, mapping


def apply_mapping(text: str, mapping: dict[str, str]) -> str:
    """The same replacements in another text of the same decision (an analysis answer, a title):
    every word whose folded form was replaced in the decision, in its own case."""
    def swap(m: re.Match) -> str:
        w = m.group(0)
        fake = mapping.get(fold(w))
        if not fake:
            return w
        return fake.upper() if w == w.upper() else _case_like(fake, w)
    return re.sub(rf"(?<![{UP}{LOW}])[{UP}{LOW}]+(?![{UP}{LOW}])", swap, text)


def anonymise_rows(rows: list[dict], reference: list[str] = (), force: bool = False) -> tuple[list[dict], list[str]]:
    """Rows with their text, title and answers anonymised ("anonymised": true), and the ids dropped.
    ``reference``: more decision texts to learn ordinary words and places from (a small fetch reads
    them from the large export)."""
    texts = [r.get("text") or "" for r in rows] + list(reference)
    common = common_words(texts)
    places = place_words(texts)
    known = known_first_names(texts)
    kept, dropped = [], []
    for r in rows:
        if r.get("anonymised") and not force:
            kept.append(r)
            continue
        text, mapping = anonymise(r.get("text") or "", r["id"], common, places, known)
        if text is None:
            dropped.append(r["id"])
            continue
        r = dict(r, text=text, anonymised=True, title=apply_mapping(r.get("title") or "", mapping))
        r["answers"] = [dict(a, answer=apply_mapping(a.get("answer") or "", mapping)) for a in r.get("answers") or []]
        kept.append(r)
    return kept, dropped


def read_texts(paths) -> list[str]:
    out = []
    for p in paths:
        p = Path(p).expanduser()
        if p.exists():
            out += [json.loads(x).get("text") or "" for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
    return out


def write_rows(path: Path, rows: list[dict]) -> None:
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def rewrite(path: Path, check: bool, reference: list[str], force: bool = False) -> int:
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    skipped = [r for r in rows if not r.get("text")]       # fetch bookkeeping: decisions left out
    kept, dropped = anonymise_rows([r for r in rows if r.get("text")], reference, force)
    kept += skipped
    print(f"anonymise: {path}: {len(kept)} kept, {len(dropped)} dropped (a name may have survived)"
          + (" [check only]" if check else ""))
    if not check:
        write_rows(path, kept)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="+")
    ap.add_argument("--check", action="store_true", help="report only, write nothing")
    ap.add_argument("--force", action="store_true",
                    help="run again over decisions already anonymised (after the anonymiser improved)")
    ap.add_argument("--reference", nargs="*", default=["~/oqup/legal/decisions.jsonl"],
                    help="other decision files to learn ordinary words and places from")
    args = ap.parse_args(argv)
    reference = read_texts(r for r in args.reference if Path(r).expanduser() not in
                           {Path(f).expanduser() for f in args.files})
    for f in args.files:
        rewrite(Path(f).expanduser(), args.check, reference, args.force)
    return 0


if __name__ == "__main__":
    sys.exit(main())
