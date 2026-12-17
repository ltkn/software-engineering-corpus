"""Order and product JSON helpers."""
from __future__ import annotations
import json


def dumps(value) -> str:
    return json.dumps(value, sort_keys=True)


def loads(text: str):
    return json.loads(text)
