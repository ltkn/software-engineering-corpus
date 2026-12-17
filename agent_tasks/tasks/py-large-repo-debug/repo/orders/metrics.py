"""Simple counters for the service (no external dependencies)."""
from __future__ import annotations
from collections import Counter


class Metrics:
    def __init__(self):
        self.counts = Counter()

    def inc(self, name: str, n: int = 1):
        self.counts[name] += n

    def snapshot(self):
        return dict(self.counts)
