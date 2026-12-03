package answers;

import static org.junit.jupiter.api.Assertions.assertEquals;

import answers.Analysis.Head;
import answers.Analysis.Lawyer;
import answers.Analysis.Outcome;
import answers.Analysis.Party;
import java.util.List;
import org.junit.jupiter.api.Test;

class AnswerCheckRulesTest {

    static final String TEXT = """
        COUR D'APPEL D'AIX-EN-PROVENCE - Chambre 1-4
        APPELANTE : Madame [B] [L], représentée par Maître Anne-Laure DE LA ROCHE, avocat au barreau
        d'AIX-EN-PROVENCE, et assistée de Me GRÉGOIRE Jean-Éric, avocat plaidant au barreau de NICE
        INTIMÉ : Monsieur [M] [L], représenté par Me Paul MARTINEZ, avocat au barreau de MARSEILLE
        INTIMÉE : Madame [R] [L], représentée par Me Hélène D'ESTIENNE, avocat au barreau de TOULON
        """;

    static Party party(String label, int camp, Outcome outcome, String... lawyers) {
        return new Party(label, camp, false, outcome,
            java.util.Arrays.stream(lawyers).map(n -> new Lawyer(n, null)).toList());
    }

    static List<String> check(List<Party> parties, List<Head> heads) {
        return AnswerCheck.problems(new Analysis(parties, heads), TEXT);
    }

    @Test
    void foldedNamesMatchHoweverTheCourtWroteThem() {
        assertEquals(List.of(), check(List.of(
            party("[B] [L]", 1, Outcome.OBTIENT_RIEN, "Anne-Laure DE LA ROCHE", "DE LA ROCHE Anne Laure",
                  "Me Jean-Éric GREGOIRE", "jean eric grégoire", "Maître Paul Martinez"),
            party("[R] [L]", 2, Outcome.OBTIENT_TOUT, "Hélène d'Estienne", "D ESTIENNE Helene")), List.of()));
    }

    @Test
    void aNameIsMatchedAsWholeWordsOnly() {
        // "Paul MARTIN" is inside "Paul MARTINEZ"; "Hélène ESTIENNE" skips the "D'" of "D'ESTIENNE".
        assertEquals(List.of("avocat-absent: Paul MARTIN", "avocat-absent: Hélène ESTIENNE"),
            check(List.of(party("[M] [L]", 1, Outcome.OBTIENT_TOUT, "Paul MARTIN", "Hélène ESTIENNE")), List.of()));
    }

    @Test
    void oneWordIsNotAName() {
        assertEquals(List.of("nom-incomplet: Me MARTINEZ", "nom-incomplet: Maître"),
            check(List.of(party("[M] [L]", 1, Outcome.OBTIENT_TOUT, "Me MARTINEZ", "Maître")), List.of()));
    }

    @Test
    void aLawyerForSeveralPartiesIsReportedOnce() {
        assertEquals(List.of("avocat-absent: Luc NOËL"), check(List.of(
            party("[B] [L]", 1, Outcome.OBTIENT_RIEN, "Luc NOËL"),
            party("[R] [L]", 1, Outcome.OBTIENT_RIEN, "Luc NOËL")), List.of()));
    }

    @Test
    void campsAreCheckedOnBothSidesOfAHead() {
        List<Party> parties = List.of(party("[B] [L]", 1, Outcome.OBTIENT_RIEN), party("[M] [L]", 2, Outcome.SANS_OBJET));
        assertEquals(List.of("camp-inconnu: 4", "camp-inconnu: 3", "camp-contre-lui-meme: rapport_donation"),
            check(parties, List.of(
                new Head("recel_successoral", 4, List.of(1, 3), true, "rejete"),
                new Head("rapport_donation", 2, List.of(2, 3, 1), false, "accorde"))));
    }

    @Test
    void opposedCampsCannotBothWinAPrincipalHead() {
        List<Party> parties = List.of(
            party("[B] [L]", 1, Outcome.OBTIENT_MAJORITE), party("[M] [L]", 2, Outcome.OBTIENT_TOUT),
            party("[R] [L]", 3, Outcome.OBTIENT_TOUT));
        assertEquals(List.of("issues-incompatibles: 1/2"), check(parties, List.of(
            new Head("indemnite_occupation", 2, List.of(1), true, "accorde_majorite"),
            new Head("ouverture_partage", 1, List.of(2), true, "accorde"),
            // camp 3 opposes camp 1 only on a secondary head: no contradiction
            new Head("avance_provision", 3, List.of(1), false, "rejete"))));
    }

    @Test
    void campsThatNeverOpposeEachOtherMayBothWin() {
        List<Party> parties = List.of(party("[B] [L]", 1, Outcome.OBTIENT_TOUT), party("[M] [L]", 2, Outcome.OBTIENT_TOUT),
            party("[R] [L]", 3, Outcome.OBTIENT_RIEN));
        assertEquals(List.of(), check(parties, List.of(
            new Head("ouverture_partage", 1, List.of(3), true, "accorde"),
            new Head("attribution_preferentielle", 2, List.of(3), true, "accorde"))));
    }

    @Test
    void anUnknownOutcomeOfADefaultingPartyIsFine() {
        Party absent = new Party("[M] [L]", 2, true, Outcome.INCONNU, List.of());
        Party lost = new Party("[R] [L]", 3, true, Outcome.OBTIENT_RIEN, List.of());
        assertEquals(List.of("defaillante-avec-issue: [R] [L]"), check(List.of(absent, lost), List.of()));
    }

    @Test
    void messagesComeInTheDocumentedOrder() {
        Party p = new Party("[R] [L]", 1, true, Outcome.OBTIENT_TOUT, List.of(new Lawyer("Zoé", null)));
        Party q = party("[M] [L]", 2, Outcome.OBTIENT_TOUT);
        assertEquals(List.of("nom-incomplet: Zoé", "camp-inconnu: 9", "issues-incompatibles: 1/2",
                             "defaillante-avec-issue: [R] [L]"),
            check(List.of(p, q), List.of(new Head("x", 2, List.of(1, 9), true, "accorde"))));
    }
}
