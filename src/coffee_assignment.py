"""
Coffee Assignment Engine
========================

Turns a "Roaster's Choice / Rotating" subscription line item into a NAMED coffee
that a packer can actually pull off the shelf, plus one ALTERNATE they
can substitute if the primary bucket is low.

Design rules:

1. Every rotating line item gets a PRIMARY coffee and ONE ALTERNATE.
2. Both are currently in stock.
3. Neither repeats what that customer received last time. Because the packer
   picks whichever bucket has more coffee in it, we do not know which of the two
   they actually used, so BOTH entries of the previous cycle are treated as
   "already given" and are blocked.
4. There is a house rotation so the shop only has one or two buckets open at a
   time. A customer only drifts off the house pick when the house pick would
   repeat on them. That is what silently fixes the weekly-subscriber problem:
   a weekly customer hits the same 14-day house cycle twice, and the second
   time the no-repeat filter moves them forward on its own. No separate weekly
   rotation to maintain.
5. Deterministic. Same inputs, same output, every time. Re-running the label
   job on the same day reprints the SAME coffee (idempotent by line-item key),
   so a reprint never contradicts a label already stuck on a bag.

This module is pure: no network, no Shopify, no clock beyond the run_date you
pass in. That is what makes it testable.
"""

from __future__ import annotations

import datetime
import json
import os
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional, Sequence, Iterable, Tuple


HISTORY_VERSION = 1

POOL_STANDARD = "standard"
POOL_MICRO_LOT = "micro_lot"
POOL_DECAF = "decaf"


# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Coffee:
    """One coffee that the rotation is allowed to assign."""
    title: str
    in_stock: bool = True
    is_micro_lot: bool = False
    is_decaf: bool = False

    def pool(self) -> str:
        if self.is_decaf:
            return POOL_DECAF
        if self.is_micro_lot:
            return POOL_MICRO_LOT
        return POOL_STANDARD


@dataclass(frozen=True)
class RotationSlot:
    """
    One step of the Daily Rotation as the roaster lists it: a name and the coffee(s)
    that fill it. Most slots hold one coffee; "Single Origin" holds three and
    the fulfillment team may use any of them.
    """
    name: str
    coffees: Tuple[str, ...]
    note: str = ""


@dataclass
class AssignmentRequest:
    """A single line item that needs a named coffee."""
    key: str                      # stable, unique: "<order_id>:<line_item_id>[:<unit>]"
    customer_id: str
    customer_name: str
    pool: str = POOL_STANDARD
    order_name: str = ""


@dataclass
class Assignment:
    """What the label should print for one line item."""
    key: str
    customer_id: str
    customer_name: str
    date: str
    cycle: int
    pool: str
    primary: str
    alternate: Optional[str]
    order_name: str = ""
    reason: str = ""              # why we drifted off the house pick, for the audit trail
    slot: str = ""                # which step of the Daily Rotation this came from, if any

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------------
# History store
# ---------------------------------------------------------------------------

class AssignmentHistory:
    """
    Durable record of who got which coffee. This is the file that replaces the
    paper sheet on the wall.

    Stored as JSON so it is diffable, greppable and survives in git.
    """

    def __init__(self, records: Optional[List[dict]] = None, path: Optional[str] = None):
        self.path = path
        self.records: List[dict] = list(records or [])

    # -- persistence ------------------------------------------------------

    @classmethod
    def load(cls, path: str) -> "AssignmentHistory":
        if not os.path.exists(path):
            return cls(records=[], path=path)
        try:
            with open(path, "r", encoding="utf-8") as fh:
                blob = json.load(fh)
        except (json.JSONDecodeError, OSError) as exc:
            # Never lose the ability to print labels because history is corrupt.
            print(f"  [WARNING] Could not read assignment history at {path}: {exc}")
            print(f"  [WARNING] Continuing with EMPTY history. Repeats are possible this run.")
            return cls(records=[], path=path)
        return cls(records=blob.get("assignments", []), path=path)

    def save(self, path: Optional[str] = None) -> str:
        target = path or self.path
        if not target:
            raise ValueError("No path to save assignment history to")
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        payload = {
            "version": HISTORY_VERSION,
            "_comment": (
                "Auto-generated by src/coffee_assignment.py. This is the durable record "
                "of which coffee each subscriber received, and it is what stops a customer "
                "getting the same coffee twice in a row. Do not hand-edit unless you mean it."
            ),
            "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "assignments": self.records,
        }
        tmp = target + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, sort_keys=False)
            fh.write("\n")
        os.replace(tmp, target)
        return target

    # -- queries ----------------------------------------------------------

    def by_key(self, key: str) -> Optional[dict]:
        """Idempotency: has this exact line item already been assigned?"""
        for rec in reversed(self.records):
            if rec.get("key") == key:
                return rec
        return None

    def for_customer(self, customer_id: str) -> List[dict]:
        """All assignments for a customer, oldest first."""
        return [r for r in self.records if str(r.get("customer_id")) == str(customer_id)]

    def recent_coffees(self, customer_id: str, lookback: int) -> List[str]:
        """
        Coffees this customer must NOT be given again, newest cycle first.

        Both the primary AND the alternate of each recent assignment count,
        because the packer may have substituted at the bench and we cannot
        know which bag actually went out.
        """
        hist = self.for_customer(customer_id)
        blocked: List[str] = []
        for rec in reversed(hist):
            if lookback <= 0:
                break
            for name in (rec.get("primary"), rec.get("alternate")):
                if name and name not in blocked:
                    blocked.append(name)
            lookback -= 1
        return blocked

    def last_primary(self, customer_id: str) -> Optional[str]:
        hist = self.for_customer(customer_id)
        return hist[-1].get("primary") if hist else None

    def cadence_days(self, customer_id: str) -> Optional[float]:
        """
        Median gap in days between this customer's assignments. Used to widen the
        no-repeat window for frequent (weekly) subscribers so they see more
        variety before anything comes round again.
        """
        dates = []
        for rec in self.for_customer(customer_id):
            try:
                dates.append(datetime.date.fromisoformat(rec["date"]))
            except (KeyError, ValueError):
                continue
        dates.sort()
        if len(dates) < 2:
            return None
        gaps = sorted((dates[i + 1] - dates[i]).days for i in range(len(dates) - 1))
        mid = len(gaps) // 2
        return float(gaps[mid]) if len(gaps) % 2 else (gaps[mid - 1] + gaps[mid]) / 2.0

    def append(self, assignment: Assignment) -> None:
        self.records.append(assignment.to_dict())


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

class CoffeeAssignmentEngine:
    """Deterministic assignment of named coffees to rotating subscription items."""

    def __init__(
        self,
        catalog: Sequence[Coffee],
        history: AssignmentHistory,
        cycle_days: int = 14,
        cycle_epoch: datetime.date = datetime.date(2026, 1, 5),
        lookback_cycles: int = 2,
        weekly_picks: Optional[Dict[str, str]] = None,
        weekly_alternates: Optional[Dict[str, str]] = None,
        unlisted_picks: Optional[Iterable[str]] = None,
        rotation: Optional[Sequence[RotationSlot]] = None,
    ):
        self.catalog = list(catalog)
        self.history = history
        self.cycle_days = max(1, int(cycle_days))
        self.cycle_epoch = cycle_epoch
        self.lookback_cycles = max(1, int(lookback_cycles))
        # The Daily Rotation as an ordered list of slots (config
        # roasters_choice_rotation). None = every in-stock standard coffee,
        # alphabetical.
        self.rotation: List[RotationSlot] = list(rotation or [])
        # {pool: exact title} explicit backups for this week's picks.
        self.weekly_alternates: Dict[str, str] = {
            k: v for k, v in (weekly_alternates or {}).items() if isinstance(v, str) and v.strip()
        }
        # Titles the roaster named that are not on Shopify (yet). They print as typed.
        self.unlisted_picks = {t.strip().lower() for t in (unlisted_picks or []) if t and t.strip()}
        # {pool: exact catalog title}. This week's hand-picked coffee per pool
        # (config/this_week.json). Everyone in that pool gets it as PRIMARY this
        # week, unless it is the very coffee that customer had last time.
        self.weekly_picks: Dict[str, str] = {
            k: v for k, v in (weekly_picks or {}).items() if isinstance(v, str) and v.strip()
        }

    # -- pools ------------------------------------------------------------

    def pool_members(self, pool: str) -> List[Coffee]:
        """
        In-stock coffees for a pool, in a stable order.

        Sorted by title so the house rotation is reproducible on any machine and
        does not depend on the order Shopify happened to return products in.
        """
        return sorted(
            (c for c in self.catalog if c.in_stock and c.pool() == pool),
            key=lambda c: c.title.lower(),
        )

    def cycle_index(self, run_date: datetime.date) -> int:
        return (run_date - self.cycle_epoch).days // self.cycle_days

    def weekly_pick_for(self, pool: str) -> Optional[Coffee]:
        """This week's hand-picked coffee for a pool, only if it is set AND in stock."""
        want = (self.weekly_picks.get(pool) or "").strip().lower()
        if not want:
            return None
        for coffee in self.pool_members(pool):
            if coffee.title.lower() == want:
                return coffee
        if want in self.unlisted_picks:
            # Roasted before it was listed on Shopify. Print exactly what was typed.
            return Coffee(title=self.weekly_picks[pool].strip(), in_stock=True,
                          is_micro_lot=(pool == POOL_MICRO_LOT), is_decaf=(pool == POOL_DECAF))
        return None

    def _in_stock_titles(self) -> Dict[str, Coffee]:
        return {c.title.lower(): c for c in self.catalog if c.in_stock}

    def available_slots(self) -> List[RotationSlot]:
        """Slots with at least one in-stock coffee, in the configured order."""
        stock = self._in_stock_titles()
        return [s for s in self.rotation if any(c.lower() in stock for c in s.coffees)]

    def _candidates(self, pool: str, run_date: datetime.date) -> Tuple[List[Coffee], int, str]:
        """
        The ordered list of coffees to walk for this pool today, where to start
        walking, and the name of the slot at the start (empty when the pool has
        no slot rotation).

        Daily Rotation with slots: this cycle's slot comes first, then the rest
        of the list in order, wrapping. Inside a multi-coffee slot the order
        also advances once per full pass, so successive Single Origin weeks
        lead with a different origin.
        """
        cycle = self.cycle_index(run_date)
        if pool == POOL_STANDARD and self.rotation:
            slots = self.available_slots()
            if slots:
                stock = self._in_stock_titles()
                n = len(slots)
                start = cycle % n
                passes = cycle // n
                ordered: List[Coffee] = []
                for k in range(n):
                    slot = slots[(start + k) % n]
                    coffees = [stock[c.lower()] for c in slot.coffees if c.lower() in stock]
                    if not coffees:
                        continue
                    shift = passes % len(coffees)
                    coffees = coffees[shift:] + coffees[:shift]
                    for c in coffees:
                        if c.title not in [o.title for o in ordered]:
                            ordered.append(c)
                return ordered, 0, slots[start].name
        members = self.pool_members(pool)
        return members, (cycle % len(members) if members else 0), ""

    def house_pick(self, pool: str, run_date: datetime.date) -> Tuple[Optional[str], Optional[str], str]:
        """
        What a brand-new customer in this pool would be handed today:
        (primary, alternate, reason). Used for the daily sheet, so the sheet
        shows the same coffee the stickers do. Never touches the history.
        """
        probe = AssignmentRequest(
            key=f"__preview__:{pool}:{run_date.isoformat()}",
            customer_id="__preview__",
            customer_name="preview",
            pool=pool,
        )
        try:
            a = self.assign(probe, run_date)
        except NoStockError:
            return None, None, "no in-stock coffee in this pool"
        return a.primary, a.alternate, a.reason

    # -- the actual decision ---------------------------------------------

    def _effective_lookback(self, customer_id: str) -> int:
        """
        Weekly subscribers move through the rotation twice as fast as the house
        cycle, so they need a longer memory to feel varied. Monthly subscribers
        need less. This is the piece that replaces a separate weekly rotation.
        """
        cadence = self.history.cadence_days(customer_id)
        if cadence is None:
            return self.lookback_cycles
        if cadence <= 10:            # weekly
            return self.lookback_cycles + 2
        if cadence <= 20:            # every two weeks
            return self.lookback_cycles + 1
        return self.lookback_cycles  # monthly or slower

    def _pick_pair(
        self,
        members: List[Coffee],
        start: int,
        blocked: Iterable[str],
    ) -> List[str]:
        """Walk the rotation forward from `start`, skipping blocked coffees."""
        blocked_set = {b.lower() for b in blocked}
        picked: List[str] = []
        n = len(members)
        for step in range(n):
            candidate = members[(start + step) % n]
            if candidate.title.lower() in blocked_set:
                continue
            if candidate.title in picked:
                continue
            picked.append(candidate.title)
            if len(picked) == 2:
                break
        return picked

    def assign(self, request: AssignmentRequest, run_date: datetime.date) -> Assignment:
        """
        Assign a primary and an alternate coffee to one line item.

        Idempotent: if this exact key was assigned before, the earlier answer is
        returned unchanged so a reprint matches the label already on the bag.
        """
        existing = self.history.by_key(request.key)
        if existing:
            return Assignment(
                key=existing["key"],
                customer_id=existing["customer_id"],
                customer_name=existing.get("customer_name", request.customer_name),
                date=existing["date"],
                cycle=existing["cycle"],
                pool=existing.get("pool", request.pool),
                primary=existing["primary"],
                alternate=existing.get("alternate"),
                order_name=existing.get("order_name", request.order_name),
                reason="reprint of existing assignment",
                slot=existing.get("slot", ""),
            )

        members, house_start, slot_name = self._candidates(request.pool, run_date)
        weekly = self.weekly_pick_for(request.pool)
        if not members and weekly is None:
            raise NoStockError(
                f"No in-stock coffee available in the '{request.pool}' pool for "
                f"{request.customer_name} ({request.order_name}). "
                f"Check Shopify inventory before printing."
            )

        cycle = self.cycle_index(run_date)

        lookback = self._effective_lookback(request.customer_id)
        reason = f"house rotation: {slot_name}" if slot_name else "house rotation"
        extra_block: List[str] = []
        weekly_skipped = False

        # ---- this week's pick (config/this_week.json) --------------------
        # The roaster names the coffee of the week; everyone in the pool gets it as
        # PRIMARY. The one exception is a customer whose LAST bag was already
        # that coffee (a weekly subscriber when the week's pick did not change):
        # they fall through to the house rotation with it blocked, so nobody
        # ever gets the same coffee twice running.
        if weekly is not None:
            last = self.history.last_primary(request.customer_id)
            if last and last.lower() == weekly.title.lower() and members:
                weekly_skipped = True
                extra_block.append(weekly.title)
            else:
                explicit_alt = self.weekly_alternates.get(request.pool)
                if explicit_alt and explicit_alt.lower() != weekly.title.lower():
                    alternate = explicit_alt
                else:
                    blocked = list(self.history.recent_coffees(request.customer_id, lookback))
                    blocked.append(weekly.title)
                    alts = self._pick_pair(members, house_start, blocked)
                    alternate = alts[0] if alts else next(
                        (c.title for c in members if c.title.lower() != weekly.title.lower()), None
                    )
                return Assignment(
                    key=request.key,
                    customer_id=request.customer_id,
                    customer_name=request.customer_name,
                    date=run_date.isoformat(),
                    cycle=cycle,
                    pool=request.pool,
                    primary=weekly.title,
                    alternate=alternate,
                    order_name=request.order_name,
                    reason="this week's pick",
                    slot="this week's pick",
                )

        if not members:
            raise NoStockError(
                f"No in-stock coffee available in the '{request.pool}' pool for "
                f"{request.customer_name} ({request.order_name})."
            )

        # Degradation ladder: relax the memory only as far as we must, so the
        # "never twice in a row" promise survives even a two-coffee micro lot pool.
        picked: List[str] = []
        while lookback > 0:
            blocked = list(self.history.recent_coffees(request.customer_id, lookback)) + extra_block
            picked = self._pick_pair(members, house_start, blocked)
            if len(picked) == 2:
                if blocked and picked[0].lower() != members[house_start].title.lower():
                    reason = f"skipped house pick, blocked by last {lookback} cycle(s)"
                break
            lookback -= 1
            reason = f"relaxed no-repeat window to {lookback} cycle(s), pool has only {len(members)}"

        if len(picked) < 2:
            # Last resort: block only the coffee they most recently had as PRIMARY.
            last = self.history.last_primary(request.customer_id)
            blocked = ([last] if last else []) + extra_block
            picked = self._pick_pair(members, house_start, blocked)
            reason = "pool too small for a full fresh pair; only the last primary is excluded"

        if not picked:
            # Pool of one, and they had it last time. Nothing honest left to do
            # but repeat it and say so out loud.
            picked = [members[house_start].title]
            reason = "ONLY ONE COFFEE IN STOCK FOR THIS POOL - repeat unavoidable"

        primary = picked[0]
        alternate = picked[1] if len(picked) > 1 else None
        if weekly_skipped:
            reason = f"this week's pick skipped: customer had it last time; {reason}"

        return Assignment(
            key=request.key,
            customer_id=request.customer_id,
            customer_name=request.customer_name,
            date=run_date.isoformat(),
            cycle=cycle,
            pool=request.pool,
            primary=primary,
            alternate=alternate,
            order_name=request.order_name,
            reason=reason,
            slot=slot_name,
        )

    def assign_all(
        self,
        requests: Sequence[AssignmentRequest],
        run_date: datetime.date,
        record: bool = True,
    ) -> List[Assignment]:
        """
        Assign a whole run. Later requests see earlier ones, so two line items on
        the same order for the same customer do not both get the same coffee.
        """
        out: List[Assignment] = []
        for req in requests:
            was_reprint = self.history.by_key(req.key) is not None
            assignment = self.assign(req, run_date)
            if record and not was_reprint:
                self.history.append(assignment)
            out.append(assignment)
        return out


class NoStockError(RuntimeError):
    """Raised when a pool has no in-stock coffee at all."""


__all__ = [
    "Coffee",
    "RotationSlot",
    "AssignmentRequest",
    "Assignment",
    "AssignmentHistory",
    "CoffeeAssignmentEngine",
    "NoStockError",
    "POOL_STANDARD",
    "POOL_MICRO_LOT",
    "POOL_DECAF",
]
