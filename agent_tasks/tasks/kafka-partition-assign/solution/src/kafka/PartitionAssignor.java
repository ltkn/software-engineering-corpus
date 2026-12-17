package kafka;

import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeSet;

public final class PartitionAssignor {
    public record Assignment(Map<String, List<String>> owned,
                              Map<String, List<String>> assigned,
                              Map<String, List<String>> revoked) {}

    public static Assignment assign(List<String> members,
                                    Map<String, List<String>> subscriptions,
                                    Map<String, List<String>> previous,
                                    Map<String, Integer> partitions) {
        List<String> ms = new ArrayList<>(new TreeSet<>(members));
        Map<String, List<String>> owned = new LinkedHashMap<>();
        Map<String, List<String>> assigned = new LinkedHashMap<>();
        Map<String, List<String>> revoked = new LinkedHashMap<>();
        for (String m : ms) owned.put(m, new ArrayList<>());
        for (String m : ms) {
            for (String p : previous.getOrDefault(m, List.of())) {
                int i = p.lastIndexOf('-');
                String topic = i < 0 ? "" : p.substring(0, i);
                boolean keep = false;
                if (i > 0 && subscriptions.getOrDefault(m, List.of()).contains(topic)) {
                    try {
                        int n = Integer.parseInt(p.substring(i + 1));
                        keep = n >= 0 && n < partitions.getOrDefault(topic, 0);
                    } catch (NumberFormatException e) {
                        keep = false;
                    }
                }
                if (keep) owned.get(m).add(p);
                else revoked.computeIfAbsent(m, k -> new ArrayList<>()).add(p);
            }
        }
        for (String topic : new TreeSet<>(partitions.keySet())) {
            for (int n = 0; n < partitions.get(topic); n++) {
                String p = topic + "-" + n;
                boolean taken = false;
                for (String m : ms) if (owned.get(m).contains(p)) taken = true;
                if (taken) continue;
                String best = null;
                for (String m : ms) {
                    if (!subscriptions.getOrDefault(m, List.of()).contains(topic)) continue;
                    if (best == null || owned.get(m).size() < owned.get(best).size()) best = m;
                }
                if (best != null) {
                    owned.get(best).add(p);
                    assigned.computeIfAbsent(best, k -> new ArrayList<>()).add(p);
                }
            }
        }
        for (String m : ms) {
            Collections.sort(owned.get(m));
            Collections.sort(assigned.getOrDefault(m, new ArrayList<>()));
            Collections.sort(revoked.getOrDefault(m, new ArrayList<>()));
        }
        assigned.entrySet().removeIf(e -> e.getValue().isEmpty());
        revoked.entrySet().removeIf(e -> e.getValue().isEmpty());
        return new Assignment(owned, assigned, revoked);
    }
}
