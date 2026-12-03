#!/usr/bin/env python3
"""test_legal_anon.py — the anonymiser on the forms court texts write names in (invented names only).

    python3 scripts/testing/test_legal_anon.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import legal_anon as la  # noqa: E402

FILLER = ("Le tribunal statue sur la demande en partage. La décision est claire et le chèque en blanc "
          "a été remis. Vu l'article 815 du code civil, la partie demande la vente du bien. ") * 4

DECISION = """COUR D'APPEL D'AIX-EN-PROVENCE
Chambre 1-4
APPELANTE
Madame [B] [L], représentée par Me Odile BRASSENX-TREMOLAT de la SCP BRASSENX, QUINTARD & ASSOCIES,
avocat au barreau d'AIX-EN-PROVENCE, et assistée de Me QUINTARD Jean- Firmin, avocat plaidant au barreau de NICE
INTIMÉ
Monsieur [M] [L], représenté par Maître Claire DE LA VERNOUX, avocat au barreau de TOULON
COMPOSITION DE LA COUR
Madame Rosalie PLANTEVIGNE, Présidente
Monsieur Aubin Kermadec, Conseiller
Président : ESCOFFRAY Ghislaine, Vice-Présidente
Greffier lors des débats : Mme Ondine TRUBLAC.
ConseillerMadame Ysaline FRESQUET, Conseiller
Me Hector BLANC, avocat au barreau de NICE
Mme V. QUERBALEC, Vice Procureur Placée. Mme Sidonie NICE, Présidente. Monsieur le Préfet de la Région.
""" + FILLER + """
PAR CES MOTIFS
Signé par Madame Rosalie PLANTEVIGNE, présidente, et par Mme Ondine TRUBLAC, greffier.
"""
REAL = ["BRASSENX", "TREMOLAT", "QUINTARD", "Firmin", "Odile", "VERNOUX", "PLANTEVIGNE", "Rosalie",
        "Kermadec", "Aubin", "ESCOFFRAY", "Ghislaine", "TRUBLAC", "Ondine", "FRESQUET", "Ysaline", "Hector",
        "QUERBALEC", "Sidonie", "Mme Sidonie NICE"]


def check(cond, msg):
    if not cond:
        print(f"FAIL: {msg}", file=sys.stderr)
        sys.exit(1)
    print(f"ok   {msg}")


def main():
    texts = [DECISION] + [FILLER] * 5
    common, places = la.common_words(texts), la.place_words(texts)
    out, mapping = la.anonymise(DECISION, "t1", common, places)
    check(out is not None, f"decision kept ({mapping.get('reason')})")
    left = [w for w in REAL if w in out]
    check(not left, f"every invented-real name replaced (left: {left})")
    check("barreau d'AIX-EN-PROVENCE" in out and "barreau de NICE" in out and "barreau de TOULON" in out,
          "bars and court seats untouched, even when a judge's surname is a city")
    check("le Préfet de la Région" in out, "offices after a title are not names")
    check("en blanc" in out and "est claire" in out and "Vu l'article" in out,
          "ordinary words that look like names untouched (blanc, claire, Vu)")
    fake = mapping[la.fold("PLANTEVIGNE")]
    check(out.count(fake.upper()) == 2, "a judge named twice gets the same invented name twice")
    check(f"Madame {mapping['ROSALIE']} {fake.upper()}" in out and mapping["ROSALIE"] in la.FEMALE,
          "a first name after Madame gets a female invented first name")
    check(mapping["CLAIRE"] in out.split("Maître ", 1)[1][:20], "a first name that is also a word is replaced beside a title")
    again, _ = la.anonymise(DECISION, "t1", common, places)
    check(again == out, "deterministic for a decision")
    answer = '{"avocats": [{"nom": "Odile BRASSENX-TREMOLAT"}, {"nom": "Jean-Firmin QUINTARD"}]}'
    mapped = la.apply_mapping(answer, mapping)
    check("BRASSENX" not in mapped and "QUINTARD" not in mapped and "Odile" not in mapped,
          "the app's answer gets the same names as the decision")
    rows, dropped = la.anonymise_rows([{"id": "a", "text": DECISION, "answers": [{"answer": answer}]}],
                                      reference=[FILLER] * 5)
    check(rows and rows[0]["anonymised"] and not dropped, "rows are marked anonymised")
    print("all anonymiser checks passed")


if __name__ == "__main__":
    main()
