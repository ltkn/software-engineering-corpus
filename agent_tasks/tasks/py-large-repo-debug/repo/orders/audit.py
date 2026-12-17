"""Append-only audit log for checkout events."""
from __future__ import annotations


class AuditLog:
    def __init__(self):
        self.events = []

    def record(self, event: str, **fields):
        self.events.append({"event": event, **fields})

    def for_order(self, oid):
        return [e for e in self.events if e.get("order_id") == oid]
