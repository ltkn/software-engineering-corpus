package answers;

import static org.junit.jupiter.api.Assertions.assertEquals;

import answers.Analysis.Head;
import answers.Analysis.Lawyer;
import answers.Analysis.Outcome;
import answers.Analysis.Party;
import java.util.List;
import org.junit.jupiter.api.Test;

/** A real decision (names, numbers and the bench changed or removed) and the analysis a model made of it. */
class AnswerCheckTest {

    static final String DECISION = """
        TRIBUNAL JUDICIAIRE DE MARSEILLE

        JUGEMENT - PROCEDURE ACCÉLÉRÉE AU FOND

        Débats en audience publique le : 22 Mai 2026

        N° RG 26/00418

        DEMANDERESSES

        Madame [J] [A], née le [Date naissance 1] 1994 à [Localité 1], demeurant [Adresse 1]
        (bénéficie d'une aide juridictionnelle partielle)
        représentée par Me Thomas VIDAL, avocat au barreau de MARSEILLE

        Madame [N] [T] épouse [Q], née le [Date naissance 2] 1968 à [Localité 2], demeurant [Adresse 2]
        représentée par Me Thomas VIDAL, avocat au barreau de MARSEILLE

        DEFENDEUR

        Monsieur [K] [S] [A], demeurant [Adresse 3], non comparant

        EXPOSE DU LITIGE :

        Mme [N] [Q] née [T] et M. [K] [A], aujourd'hui séparés, ont vécu en union libre. Durant leur vie
        commune, les concubins ont acquis le 2 septembre 1996 un appartement situé [Adresse 4]. Ce bien a fait
        l'objet d'une donation-partage le 18 décembre 2018 au profit de Mme [J] [A] pour la part de sa mère.

        Par assignation du 24 mars 2026, Mme [N] [Q] et Mme [J] [A] ont fait citer M. [K] [A] en application des
        articles 815-6 et 815-9 du code civil aux fins d'autoriser Mme [J] [A] à vendre seule le bien indivis pour
        un prix minimum de 115.000 euros, d'ordonner l'attribution de la moitié du prix de vente à Mme [J] [A], et
        de condamner M. [K] [A] au paiement de 2 000 euros au titre de l'article 700 du code de procédure civile.

        M. [K] [A], cité par procès-verbal de recherches infructueuses, n'a pas comparu.

        PAR CES MOTIFS

        Autorisons Mme [J] [A] à procéder à la vente sans l'autorisation du co-indivisaire ;
        Autorisons Mme [J] [A] à percevoir la part du prix de vente de l'immeuble lui revenant ;
        Rejetons toute autre demande ;
        Laissons les dépens à la charge de Mme [N] [Q] née [T] et Mme [J] [A].
        """;

    static Analysis modelAnswer(String lawyerName, Outcome defendantOutcome) {
        List<Lawyer> vidal = List.of(new Lawyer(lawyerName, "MARSEILLE"));
        return new Analysis(
            List.of(new Party("Madame [J] [A]", 1, false, Outcome.OBTIENT_TOUT, vidal),
                    new Party("Madame [N] [T] épouse [Q]", 1, false, Outcome.OBTIENT_TOUT, vidal),
                    new Party("Monsieur [K] [S] [A]", 2, true, defendantOutcome, List.of())),
            List.of(new Head("autorisation_acte", 1, List.of(), true, "accorde"),
                    new Head("licitation_vente", 1, List.of(), true, "accorde")));
    }

    @Test
    void theModelsAnswerHoldsUp() {
        assertEquals(List.of(), AnswerCheck.problems(modelAnswer("Thomas VIDAL", Outcome.SANS_OBJET), DECISION));
    }

    @Test
    void surnameFirstAndCaseDoNotMatter() {
        assertEquals(List.of(), AnswerCheck.problems(modelAnswer("vidal thomas", Outcome.SANS_OBJET), DECISION));
    }
}
