"""JSON rendering that prints money fields with exactly two decimals (42.50, not 42.5).

FastAPI converts response models to plain JSON types before the response class
sees them, and Python's json module has no per-field float formatting, so money
fields are recognised by key and formatted here.
"""

import json
from decimal import Decimal
from typing import Any

from fastapi.responses import JSONResponse

MONEY_FIELDS = frozenset({"amount"})


def render_json(content: Any) -> bytes:
    return _encode(content, key=None).encode("utf-8")


def _encode(value: Any, key: str | None) -> str:
    if isinstance(value, dict):
        items = (f"{json.dumps(str(k), ensure_ascii=False)}:{_encode(v, str(k))}" for k, v in value.items())
        return "{" + ",".join(items) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_encode(v, None) for v in value) + "]"
    if key in MONEY_FIELDS and isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        return f"{Decimal(str(value)):.2f}"
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


class MoneyJSONResponse(JSONResponse):
    def render(self, content: Any) -> bytes:
        return render_json(content)
