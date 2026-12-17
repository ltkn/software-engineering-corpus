package kafka;

import java.util.List;
import java.util.Map;

public final class PartitionAssignor {
    public record Assignment(Map<String, List<String>> owned,
                              Map<String, List<String>> assigned,
                              Map<String, List<String>> revoked) {}

    public static Assignment assign(List<String> members,
                                    Map<String, List<String>> subscriptions,
                                    Map<String, List<String>> previous,
                                    Map<String, Integer> partitions) {
        throw new UnsupportedOperationException("TODO");
    }
}
