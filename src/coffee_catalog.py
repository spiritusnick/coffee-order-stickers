"""
Coffee Catalog + Line Item Classifier
=====================================

Two jobs:

1. Turn the live Shopify product list into the set of coffees the rotation is
   allowed to assign, with an honest in-stock flag.
2. Decide, for a single order line item, whether it is a "Roaster's Choice /
   Rotating" item that needs a named coffee, and if so which pool it draws from.

Stock rule
----------
The shop does not track inventory on most coffee variants (inventory_management
is null and inventory_policy is "continue"), which means Shopify will happily
sell them forever and the quantity number goes negative. So a raw
`inventory_quantity > 0` test is WRONG here; it would drop almost the whole
catalog. A coffee counts as in stock when any of its variants is sellable:

  * inventory is untracked (mgmt is null)          -> always sellable, or
  * inventory policy is "continue" (oversell ok)   -> always sellable, or
  * inventory_quantity > 0                         -> actually on the shelf

That correctly keeps Midnight/Garden Blend/Evening Blend in, and correctly drops
Honduras Marcala (tracked by Shopify, policy "deny", quantity 0).
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from coffee_assignment import Coffee, RotationSlot, POOL_STANDARD, POOL_MICRO_LOT, POOL_DECAF


DEFAULT_CONFIG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", "rotation_config.json"
)


def load_config(path: str = None) -> dict:
    path = path or DEFAULT_CONFIG_PATH
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


# ---------------------------------------------------------------------------
# Catalog
# ---------------------------------------------------------------------------

def _variant_is_sellable(variant: Dict[str, Any]) -> bool:
    if not variant.get("inventory_management"):
        return True
    if (variant.get("inventory_policy") or "").lower() == "continue":
        return True
    try:
        return int(variant.get("inventory_quantity") or 0) > 0
    except (TypeError, ValueError):
        return False


def _tags_of(product: Dict[str, Any]) -> List[str]:
    raw = product.get("tags") or ""
    if isinstance(raw, list):
        return [str(t).strip().lower() for t in raw if str(t).strip()]
    return [t.strip().lower() for t in raw.split(",") if t.strip()]


def build_catalog(products: Sequence[Dict[str, Any]], config: dict = None) -> List[Coffee]:
    """Turn raw Shopify products into the rotation catalog."""
    config = config or load_config()
    coffee_type = (config.get("product_type_for_coffee") or "All Coffee").lower()
    micro_tags = {t.lower() for t in config.get("micro_lot_tags", [])}
    decaf_tags = {t.lower() for t in config.get("decaf_tags", [])}
    excluded = {t.lower() for t in config.get("exclude_titles", [])}
    forced = {t.lower() for t in config.get("force_include_titles", [])}

    catalog: List[Coffee] = []
    for product in products:
        title = (product.get("title") or "").strip()
        if not title:
            continue
        if (product.get("status") or "active").lower() != "active":
            continue

        is_forced = title.lower() in forced
        if not is_forced:
            if (product.get("product_type") or "").lower() != coffee_type:
                continue
            if title.lower() in excluded:
                continue

        tags = set(_tags_of(product))
        variants = product.get("variants") or []
        in_stock = any(_variant_is_sellable(v) for v in variants) if variants else False

        catalog.append(
            Coffee(
                title=title,
                in_stock=in_stock,
                is_micro_lot=bool(tags & micro_tags),
                is_decaf=bool(tags & decaf_tags),
            )
        )

    return sorted(catalog, key=lambda c: c.title.lower())


def catalog_summary(catalog: Sequence[Coffee]) -> str:
    lines = []
    for pool in (POOL_STANDARD, POOL_MICRO_LOT, POOL_DECAF):
        members = [c for c in catalog if c.pool() == pool]
        ok = [c.title for c in members if c.in_stock]
        out = [c.title for c in members if not c.in_stock]
        lines.append(f"  {pool:<10} in stock ({len(ok)}): {', '.join(ok) or 'NONE'}")
        if out:
            lines.append(f"  {'':<10} OUT OF STOCK: {', '.join(out)}")
    return "\n".join(lines)


def rotation_slots_from_config(config: dict = None) -> List[RotationSlot]:
    """The Daily Rotation as listed in rotation_config.json (may be empty)."""
    config = config or load_config()
    out: List[RotationSlot] = []
    for raw in config.get("roasters_choice_rotation") or []:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("slot") or "").strip()
        coffees = tuple(str(c).strip() for c in (raw.get("coffees") or []) if str(c).strip())
        if name and coffees:
            out.append(RotationSlot(name=name, coffees=coffees, note=str(raw.get("note") or "")))
    return out


# ---------------------------------------------------------------------------
# Line item classification
# ---------------------------------------------------------------------------

# Ordered most-specific first. First match wins.
_GRIND_PATTERNS: List[Tuple[str, str]] = [
    (r"whole\s*bean", "Whole Bean"),
    (r"french\s*press", "French Press"),
    (r"espresso\s*grind|ground\s*for\s*espresso", "Ground Espresso"),
    (r"auto\s*drip|ground\s*for\s*drip|\bdrip\b", "Ground Auto Drip"),
]

_SIZE_PATTERNS: List[Tuple[str, str]] = [
    (r"\b5\s*lb\b", "5 lb"),
    (r"\b2\s*lb\b", "2 lb"),
    (r"\b12\s*oz\b", "12 oz"),
    (r"\b4\s*oz\b", "4 oz"),
    (r"4oz\s*sampler", "4 oz"),
]


def extract_grind(variant_info: str, product_name: str = "") -> Optional[str]:
    """
    Normalise the grind to one of: Whole Bean, Ground Auto Drip,
    French Press, Ground Espresso.

    The variant is checked BEFORE the product name, so
    "House Classic Espresso - Ground for French Press" reads as French Press
    and not as espresso.
    """
    for text in (variant_info or "", product_name or ""):
        low = text.lower()
        for pattern, label in _GRIND_PATTERNS:
            if re.search(pattern, low):
                return label
    return None


def extract_size(variant_info: str, product_name: str = "", default: str = "12 oz") -> str:
    for text in (variant_info or "", product_name or ""):
        low = text.lower()
        for pattern, label in _SIZE_PATTERNS:
            if re.search(pattern, low):
                return label
    return default


def classify_line_item(
    product_name: str,
    variant_title: str,
    config: dict = None,
) -> Optional[str]:
    """
    Return the pool a rotating line item draws from, or None if this line item
    is a named coffee already and needs no assignment.

    Returns one of: "standard", "micro_lot", "decaf".
    """
    config = config or load_config()
    text = f"{product_name or ''} {variant_title or ''}".lower()

    variant_markers = [m.lower() for m in config.get("rotating_variant_markers", [])]
    product_markers = [m.lower() for m in config.get("rotating_product_markers", [])]

    is_rotating = any(m in text for m in variant_markers) or any(
        m in (product_name or "").lower() for m in product_markers
    )
    if not is_rotating:
        return None

    if any(m in text for m in [x.lower() for x in config.get("micro_lot_markers", [])]):
        return POOL_MICRO_LOT

    non_decaf = [x.lower() for x in config.get("non_decaf_markers", [])]
    if any(m in text for m in non_decaf):
        return POOL_STANDARD

    if any(m in text for m in [x.lower() for x in config.get("decaf_request_markers", [])]):
        return POOL_DECAF

    return POOL_STANDARD


def clean_product_label(product_name: str, config: dict = None) -> str:
    """
    Shorten the noisy Shopify product name for the sticker.

    "House Coffee Subscription - Rotating Roasters Choice - Rotating All
    Coffees (Non-Decaf) / Whole Bean"  ->  "House Coffee Subscription"
    """
    name = (product_name or "").strip()
    if " - " in name:
        name = name.split(" - ")[0].strip()
    if "/" in name:
        name = name.split("/")[0].strip()
    return name


# ---------------------------------------------------------------------------
# This week's picks (config/this_week.json)
# ---------------------------------------------------------------------------

DEFAULT_THIS_WEEK_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", "this_week.json"
)

# JSON key -> rotation pool
WEEK_KEYS = {
    "daily_rotation": POOL_STANDARD,
    "micro_lot": POOL_MICRO_LOT,
    "decaf": POOL_DECAF,
}

# rotation pool -> what the sheet and email call it
WEEK_LABELS = {
    POOL_STANDARD: "The Daily Rotation",
    POOL_MICRO_LOT: "Micro Lot",
    POOL_DECAF: "Decaf",
}


def read_this_week(path: str = None) -> dict:
    """Raw contents of config/this_week.json, or {} if it is missing or broken."""
    path = path or DEFAULT_THIS_WEEK_PATH
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            blob = json.load(fh)
    except (OSError, ValueError):
        return {}
    return blob if isinstance(blob, dict) else {}


def _week_date(entry: dict) -> Optional[_dt.date]:
    try:
        return _dt.date.fromisoformat(str((entry or {}).get("week_of") or ""))
    except ValueError:
        return None


def _entries(blob: dict) -> List[dict]:
    """The week entries in the file: a `weeks` list, or the flat single-week form."""
    weeks = blob.get("weeks") if isinstance(blob, dict) else None
    if isinstance(weeks, list):
        return [w for w in weeks if isinstance(w, dict)]
    return [blob] if isinstance(blob, dict) and blob else []


def active_week(blob: dict, today: _dt.date) -> dict:
    """
    The entry in force today: the newest week_of that is not in the future and
    not older than max_age_days. {} when nothing applies, so a forgotten file
    can never print last month's coffee.
    """
    try:
        max_age = int((blob or {}).get("max_age_days", 10))
    except (TypeError, ValueError):
        max_age = 10
    best, best_date = {}, None
    for entry in _entries(blob):
        week = _week_date(entry)
        if week is None:
            continue
        age = (today - week).days
        if age < 0 or age > max_age:
            continue
        if best_date is None or week > best_date:
            best, best_date = entry, week
    return best


def week_is_stale(blob: dict, today: _dt.date) -> bool:
    """True when the file exists but no entry applies today."""
    return bool(blob) and not active_week(blob, today)


def week_picks(blob: dict, today: _dt.date) -> Dict[str, str]:
    """{pool: wanted title} for the picks set on today's entry, or {}."""
    entry = active_week(blob, today)
    picks: Dict[str, str] = {}
    for key, pool in WEEK_KEYS.items():
        value = entry.get(key)
        if isinstance(value, str) and value.strip():
            picks[pool] = value.strip()
    return picks


def week_alternates(blob: dict, today: _dt.date) -> Dict[str, str]:
    """{pool: backup title} from the optional *_alternate keys on today's entry."""
    entry = active_week(blob, today)
    out: Dict[str, str] = {}
    for key, pool in WEEK_KEYS.items():
        value = entry.get(f"{key}_alternate")
        if isinstance(value, str) and value.strip():
            out[pool] = value.strip()
    return out


def _match_title(want: str, members: Sequence[Coffee], display: Dict[str, str]) -> Tuple[Optional[Coffee], List[Coffee]]:
    """Exact title, then display name, then unique substring. Returns (match, ambiguous)."""
    want_l = want.lower()
    match = next((c for c in members if c.title.lower() == want_l), None)
    if match is None and want_l in display:
        full = display[want_l].lower()
        match = next((c for c in members if c.title.lower() == full), None)
    if match is None:
        subs = [c for c in members if want_l in c.title.lower()]
        if len(subs) == 1:
            match = subs[0]
        elif len(subs) > 1:
            return None, subs
    return match, []


def resolve_week_picks(
    picks: Dict[str, str],
    catalog: Sequence[Coffee],
    config: dict = None,
) -> Tuple[Dict[str, str], List[str], List[str]]:
    """
    Turn what was typed into exact catalog titles.

    Returns (resolved, unlisted, problems):
      resolved  {pool: exact in-stock title}
      unlisted  titles that are not on Shopify at all; they are printed as
                typed (a coffee is often roasted before it is listed) and
                flagged in the email so a typo cannot hide
      problems  plain-English notes for the email and the daily sheet

    A pick that names a real coffee in the wrong pool, or one that is out of
    stock, is dropped and the automatic rotation covers that pool.
    """
    config = config or {}
    display = {str(v).lower(): k for k, v in (config.get("display_names") or {}).items()
               if not str(k).startswith("_")}
    resolved: Dict[str, str] = {}
    unlisted: List[str] = []
    problems: List[str] = []

    for pool, want in picks.items():
        label = WEEK_LABELS.get(pool, pool)
        members = [c for c in catalog if c.pool() == pool]
        match, ambiguous = _match_title(want, members, display)
        if ambiguous:
            problems.append(
                f"{label}: '{want}' matches more than one coffee "
                f"({', '.join(c.title for c in ambiguous)}); using automatic rotation."
            )
            continue
        if match is None:
            wrong_pool, _ = _match_title(want, list(catalog), display)
            if wrong_pool is not None:
                problems.append(
                    f"{label}: '{want}' is a {WEEK_LABELS.get(wrong_pool.pool(), wrong_pool.pool())} coffee, "
                    f"not a {label} coffee; using automatic rotation."
                )
            else:
                unlisted.append(want)
                resolved[pool] = want
                problems.append(f"{label}: '{want}' is not on Shopify yet; printing it exactly as typed.")
            continue
        if not match.in_stock:
            problems.append(f"{label}: '{match.title}' is out of stock in Shopify; using automatic rotation.")
            continue
        resolved[pool] = match.title

    return resolved, unlisted, problems


def resolve_week_alternates(alternates: Dict[str, str], catalog: Sequence[Coffee], config: dict = None) -> Dict[str, str]:
    """Backups resolve the same way, but an unknown name is kept as typed with no fuss."""
    config = config or {}
    display = {str(v).lower(): k for k, v in (config.get("display_names") or {}).items()
               if not str(k).startswith("_")}
    out: Dict[str, str] = {}
    for pool, want in alternates.items():
        match, ambiguous = _match_title(want, list(catalog), display)
        out[pool] = match.title if (match is not None and not ambiguous) else want
    return out


__all__ = [
    "load_config",
    "build_catalog",
    "catalog_summary",
    "classify_line_item",
    "extract_grind",
    "extract_size",
    "clean_product_label",
    "read_this_week",
    "active_week",
    "week_is_stale",
    "week_picks",
    "week_alternates",
    "resolve_week_picks",
    "resolve_week_alternates",
    "rotation_slots_from_config",
    "WEEK_KEYS",
    "WEEK_LABELS",
    "DEFAULT_THIS_WEEK_PATH",
]
