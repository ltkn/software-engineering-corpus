package answers;

import answers.Analysis.Head;
import answers.Analysis.Lawyer;
import answers.Analysis.Outcome;
import answers.Analysis.Party;
import java.text.Normalizer;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;

/**
 * Checks a model's {@link Analysis} against the text of the decision it was made from, before it is stored.
 *
 * <p>{@link #problems} returns one message per problem, in this order: lawyers (party by party, in list order),
 * then heads (in list order), then outcomes, then defaulting parties. Each message starts with its code:
 * <ul>
 *   <li>{@code "nom-incomplet: <name>"} — a lawyer's name with fewer than two words once folded (see below): a
 *       first name or a surname alone cannot identify anyone.</li>
 *   <li>{@code "avocat-absent: <name>"} — a lawyer's name does not occur in the decision as whole words. Names are
 *       compared folded: accents removed, upper case, every run of characters other than A-Z turned into one
 *       space, and a leading title "Me", "Mes", "Maître" or "Maîtres" dropped. Courts write names in the
 *       lawyer's own order or surname first ("Me VIDAL Thomas"), and a compound name may be split anywhere:
 *       "Anne-Laure DE LA ROCHE" may appear as "DE LA ROCHE Anne-Laure". A name must not match inside a longer
 *       word ("Paul MARTIN" is not in "Paul MARTINEZ").</li>
 *   <li>{@code "camp-inconnu: <camp>"} — a head names a camp (as claimant or opponent) that no party is in.</li>
 *   <li>{@code "camp-contre-lui-meme: <object>"} — a head's claimant camp is also among its opposing camps.</li>
 *   <li>{@code "issues-incompatibles: <a>/<b>"} — two camps oppose each other on a principal head (one claims,
 *       the other opposes) and a party of each obtained all or most of what it asked ({@code OBTIENT_TOUT} or
 *       {@code OBTIENT_MAJORITE}); {@code a < b}, each pair once.</li>
 *   <li>{@code "defaillante-avec-issue: <label>"} — a defaulting party with an outcome other than
 *       {@code SANS_OBJET} or {@code INCONNU}: it asked for nothing.</li>
 * </ul>
 * The same message is reported once, at its first place (a lawyer acting for two parties, a camp named by
 * several heads).
 */
public final class AnswerCheck {

    private static final Set<String> TITLES = Set.of("ME", "MES", "MAITRE", "MAITRES");

    private AnswerCheck() { }

    public static List<String> problems(Analysis analysis, String decisionText) {
        Set<String> out = new LinkedHashSet<>();
        String text = " " + fold(decisionText) + " ";
        for (Party party : analysis.parties()) {
            for (Lawyer lawyer : party.lawyers()) {
                String key = withoutTitle(fold(lawyer.name()));
                if (key.split(" ").length < 2) {
                    out.add("nom-incomplet: " + lawyer.name());
                } else if (!occurs(key, text)) {
                    out.add("avocat-absent: " + lawyer.name());
                }
            }
        }
        Set<Integer> camps = new HashSet<>();
        analysis.parties().forEach(p -> camps.add(p.camp()));
        for (Head head : analysis.heads()) {
            List<Integer> named = new ArrayList<>();
            named.add(head.claimantCamp());
            named.addAll(head.opposingCamps());
            for (int camp : named) {
                if (!camps.contains(camp)) {
                    out.add("camp-inconnu: " + camp);
                }
            }
            if (head.opposingCamps().contains(head.claimantCamp())) {
                out.add("camp-contre-lui-meme: " + head.object());
            }
        }
        Set<Integer> winning = new HashSet<>();
        for (Party p : analysis.parties()) {
            if (p.outcome() == Outcome.OBTIENT_TOUT || p.outcome() == Outcome.OBTIENT_MAJORITE) {
                winning.add(p.camp());
            }
        }
        for (Head head : analysis.heads()) {
            if (!head.principal()) {
                continue;
            }
            for (int other : head.opposingCamps()) {
                int a = Math.min(head.claimantCamp(), other);
                int b = Math.max(head.claimantCamp(), other);
                if (a != b && winning.contains(a) && winning.contains(b)) {
                    out.add("issues-incompatibles: " + a + "/" + b);
                }
            }
        }
        for (Party p : analysis.parties()) {
            if (p.defaulting() && p.outcome() != Outcome.SANS_OBJET && p.outcome() != Outcome.INCONNU) {
                out.add("defaillante-avec-issue: " + p.label());
            }
        }
        return List.copyOf(out);
    }

    static String fold(String s) {
        return Normalizer.normalize(s, Normalizer.Form.NFD)
            .replaceAll("\\p{M}+", "")
            .toUpperCase(Locale.ROOT)
            .replaceAll("[^A-Z]+", " ")
            .strip();
    }

    static String withoutTitle(String key) {
        while (true) {
            int space = key.indexOf(' ');
            String first = space < 0 ? key : key.substring(0, space);
            if (!TITLES.contains(first)) {
                return key;
            }
            key = space < 0 ? "" : key.substring(space + 1);
        }
    }

    /** The name's words in its own order, or turned at any one place, as whole words of the text. */
    static boolean occurs(String key, String paddedText) {
        for (int at = 0; at >= 0; at = key.indexOf(' ', at + 1)) {
            String turned = at == 0 ? key : key.substring(at + 1) + " " + key.substring(0, at);
            if (paddedText.contains(" " + turned + " ")) {
                return true;
            }
        }
        return false;
    }
}
