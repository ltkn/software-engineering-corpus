package answers;

import java.util.List;

/** A model's analysis of one court decision, as read from its JSON answer. */
public record Analysis(List<Party> parties, List<Head> heads) {

    /** What a party obtained on the main issue, against what it asked for. */
    public enum Outcome { OBTIENT_TOUT, OBTIENT_MAJORITE, OBTIENT_MINORITE, OBTIENT_RIEN, SANS_OBJET, INCONNU }

    /** A lawyer as the model copied it: first name then surname, without "Me". */
    public record Lawyer(String name, String bar) { }

    /**
     * A party to the decision. Parties that defend the same interests share a camp number (from 1);
     * {@code defaulting} is true when the party neither appeared nor was represented.
     */
    public record Party(String label, int camp, boolean defaulting, Outcome outcome, List<Lawyer> lawyers) { }

    /**
     * A head of claim (chef de demande) the court had to decide: the camp that makes it, the camps that asked
     * the court to reject it, whether it touches the main issue, and its result ("accorde", "rejete"...).
     */
    public record Head(String object, int claimantCamp, List<Integer> opposingCamps, boolean principal,
                       String result) { }
}
