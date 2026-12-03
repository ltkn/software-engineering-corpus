package answers;

import java.util.List;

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

    private AnswerCheck() { }

    public static List<String> problems(Analysis analysis, String decisionText) {
        return List.of(); // TODO
    }
}
