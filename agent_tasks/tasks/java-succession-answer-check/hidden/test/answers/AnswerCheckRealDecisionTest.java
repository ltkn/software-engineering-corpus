package answers;

import static org.junit.jupiter.api.Assertions.assertEquals;

import answers.Analysis.Head;
import answers.Analysis.Outcome;
import java.util.List;
import org.junit.jupiter.api.Test;

/** The real decision of AnswerCheckTest, with the analyses the check must refuse. */
class AnswerCheckRealDecisionTest {

    @Test
    void aLawyerTheDecisionDoesNotNameIsReportedOnce() {
        assertEquals(List.of("avocat-absent: Thomas VIAL"),
            AnswerCheck.problems(AnswerCheckTest.modelAnswer("Thomas VIAL", Outcome.SANS_OBJET), AnswerCheckTest.DECISION));
    }

    @Test
    void aDefaultingPartyAskedForNothing() {
        assertEquals(List.of("defaillante-avec-issue: Monsieur [K] [S] [A]"),
            AnswerCheck.problems(AnswerCheckTest.modelAnswer("Thomas VIDAL", Outcome.OBTIENT_RIEN), AnswerCheckTest.DECISION));
    }

    @Test
    void headsNameRealCamps() {
        Analysis a = new Analysis(AnswerCheckTest.modelAnswer("Thomas VIDAL", Outcome.SANS_OBJET).parties(),
            List.of(new Head("licitation_vente", 1, List.of(3), true, "accorde")));
        assertEquals(List.of("camp-inconnu: 3"), AnswerCheck.problems(a, AnswerCheckTest.DECISION));
    }
}
