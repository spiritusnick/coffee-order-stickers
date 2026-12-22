"""
Orders the packers already bagged, so the next morning's stickers do not ask them to bag it again.

Why: packers bag an order, the driver takes it but delivers the next day, the
order is still "unfulfilled" in Shopify, so it came back on the next sticker page and was re-bagged.

How it works:
  - The day an order's sticker prints, it is recorded here (data/, not in git).
  - On later days it is left off the sticker page and listed as already bagged.
  - Same-day reruns (a retry or a reprint) still include it, so nothing is lost on a bad morning.
  - It drops off once Shopify no longer lists it as unfulfilled (delivered or picked up).
"""
import datetime as dt
import json
import os
from typing import Dict, Iterable, List, Tuple


class PackedLedger:
    def __init__(self, path: str, data: Dict[str, dict] = None):
        self.path = path
        self.data = data or {}

    @classmethod
    def load(cls, path: str) -> "PackedLedger":
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                data = {}
        except (OSError, ValueError):
            data = {}
        return cls(path, data)

    @staticmethod
    def _id(order: dict) -> str:
        return str(order.get("id") or order.get("name") or "")

    def prune(self, open_orders: Iterable[dict]) -> int:
        """Forget orders that are no longer unfulfilled in Shopify."""
        open_ids = {self._id(o) for o in open_orders}
        gone = [k for k in self.data if k not in open_ids]
        for k in gone:
            del self.data[k]
        return len(gone)

    def split(self, orders: List[dict], today: dt.date) -> Tuple[List[dict], List[dict]]:
        """(to bag today, already bagged on an earlier day)."""
        fresh, waiting = [], []
        for o in orders:
            rec = self.data.get(self._id(o))
            if rec and rec.get("packed", "") < today.isoformat():
                waiting.append(o)
            else:
                fresh.append(o)
        return fresh, waiting

    def mark(self, orders: Iterable[dict], today: dt.date) -> None:
        for o in orders:
            self.data.setdefault(self._id(o), {"packed": today.isoformat(), "name": o.get("name", "")})

    def packed_on(self, order: dict) -> str:
        return (self.data.get(self._id(order)) or {}).get("packed", "")

    def save(self) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.data, fh, indent=1, sort_keys=True)
        os.replace(tmp, self.path)


def waiting_line(order: dict, packed_on: str) -> str:
    cust = order.get("customer") or {}
    who = " ".join(x for x in (cust.get("first_name"), cust.get("last_name")) if x) or \
        (order.get("shipping_address") or {}).get("name", "")
    bags = sum(int(li.get("quantity") or 0) for li in order.get("line_items") or [])
    when = ""
    if packed_on:
        d = dt.date.fromisoformat(packed_on)
        when = f", bagged {d.strftime('%a')} {d.month}/{d.day}"
    return f"{order.get('name', '')} {who} ({bags} bag{'s' if bags != 1 else ''}{when})".strip()
