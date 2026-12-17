"""In-memory order repository."""
from __future__ import annotations


class OrderRepository:
    def __init__(self):
        self._orders = {}
        self._next = 1

    def save(self, order: dict) -> dict:
        oid = order.get("id") or self._next
        self._next = max(self._next, int(oid) + 1)
        saved = {**order, "id": oid}
        self._orders[oid] = saved
        return saved

    def get(self, oid):
        return self._orders.get(oid)

    def list(self):
        return list(self._orders.values())
