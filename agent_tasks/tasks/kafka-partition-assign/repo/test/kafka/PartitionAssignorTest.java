package kafka;

import static org.junit.jupiter.api.Assertions.*;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.Test;

class PartitionAssignorTest {
    private static Map<String, List<String>> map(Object... kv) {
        Map<String, List<String>> m = new LinkedHashMap<>();
        for (int i = 0; i < kv.length; i += 2) m.put((String) kv[i], List.copyOf((List<?>) kv[i + 1]));
        return m;
    }

    @Test void stableAssignmentMovesNothing() {
        var a = PartitionAssignor.assign(List.of("a", "b"),
                map("a", List.of("t1"), "b", List.of("t1", "t2")),
                map("a", List.of("t1-0"), "b", List.of("t1-1", "t2-0")),
                Map.of("t1", 2, "t2", 1));
        assertEquals(List.of("t1-0"), a.owned().get("a"));
        assertEquals(List.of("t1-1", "t2-0"), a.owned().get("b"));
        assertTrue(a.assigned().isEmpty());
        assertTrue(a.revoked().isEmpty());
    }

    @Test void memberLeavingReassignsItsPartitions() {
        var a = PartitionAssignor.assign(List.of("b"),
                map("b", List.of("t1", "t2")),
                map("a", List.of("t1-0"), "b", List.of("t1-1", "t2-0")),
                Map.of("t1", 2, "t2", 1));
        assertEquals(List.of("t1-0", "t1-1", "t2-0"), a.owned().get("b"));
        assertEquals(List.of("t1-0"), a.assigned().get("b"));
        assertTrue(a.revoked().isEmpty());
    }

    @Test void memberLosingTopicRevokesAndOthersTakeIt() {
        var a = PartitionAssignor.assign(List.of("a", "b"),
                map("a", List.of("t1"), "b", List.of("t1", "t2")),
                map("a", List.of("t1-0", "t2-0"), "b", List.of("t1-1")),
                Map.of("t1", 2, "t2", 1));
        assertEquals(List.of("t1-0"), a.owned().get("a"));
        assertEquals(List.of("t1-1", "t2-0"), a.owned().get("b"));
        assertEquals(List.of("t2-0"), a.revoked().get("a"));
        assertEquals(List.of("t2-0"), a.assigned().get("b"));
    }

    @Test void newPartitionGoesToLeastLoadedSubscriber() {
        var a = PartitionAssignor.assign(List.of("a", "b"),
                map("a", List.of("t1"), "b", List.of("t1")),
                map("a", List.of("t1-0")), Map.of("t1", 2));
        assertEquals(List.of("t1-0"), a.owned().get("a"));
        assertEquals(List.of("t1-1"), a.owned().get("b"));
        assertEquals(List.of("t1-1"), a.assigned().get("b"));
        assertTrue(a.revoked().isEmpty());
    }
}
