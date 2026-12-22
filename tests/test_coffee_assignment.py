"""
Tests for the coffee assignment engine.

These encode what the shop actually needs, not generic happy paths:
  * every rotating line item gets a named primary and one alternate
  * both are in stock
  * neither repeats what that customer got last cycle
  * a weekly subscriber never repeats even though the house cycle is 14 days
  * out of stock coffees never appear
  * reprinting the same run gives the SAME coffee
"""

import datetime
import json
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from coffee_assignment import (  # noqa: E402
    Coffee,
    AssignmentRequest,
    AssignmentHistory,
    CoffeeAssignmentEngine,
    NoStockError,
    POOL_STANDARD,
    POOL_MICRO_LOT,
)
from coffee_catalog import (  # noqa: E402
    build_catalog,
    classify_line_item,
    extract_grind,
    extract_size,
    clean_product_label,
    load_config,
)


# --- fixtures shaped like a real catalog --------------------------

STANDARD_POOL = [
    Coffee("Midnight Dark Roast"),
    Coffee("Costa Rica Tarrazu"),
    Coffee("Ethiopia Yirgacheffe"),
    Coffee("Garden Blend"),
    Coffee("Evening Blend"),
    Coffee("House Classic Espresso"),
    Coffee("House Signature Blend"),
    Coffee("Seasonal Blend"),
]

MICRO_POOL = [
    Coffee("Tidewater Reserve", is_micro_lot=True),
    Coffee("Ember Reserve - Ethiopia Natural Process", is_micro_lot=True),
]

DECAF = [Coffee("Colombia Sugarcane Decaf", is_decaf=True)]

OUT_OF_STOCK = [Coffee("Honduras Marcala", in_stock=False)]

FULL_CATALOG = STANDARD_POOL + MICRO_POOL + DECAF + OUT_OF_STOCK

CFG = load_config()


def make_engine(catalog=None, history=None, lookback=2):
    return CoffeeAssignmentEngine(
        catalog=catalog if catalog is not None else FULL_CATALOG,
        history=history or AssignmentHistory(),
        cycle_days=14,
        cycle_epoch=datetime.date(2026, 1, 5),
        lookback_cycles=lookback,
    )


def req(customer="cust-1", key=None, pool=POOL_STANDARD, name="Test Customer"):
    return AssignmentRequest(
        key=key or f"{customer}-{pool}",
        customer_id=customer,
        customer_name=name,
        pool=pool,
        order_name="ORD0001",
    )


# --- core requirement: a real coffee name, never "rotating" ----------------

def test_assignment_returns_a_real_coffee_name_not_rotating():
    eng = make_engine()
    a = eng.assign(req(), datetime.date(2026, 8, 29))
    assert a.primary in [c.title for c in STANDARD_POOL]
    assert "rotating" not in a.primary.lower()
    assert "roaster" not in a.primary.lower()


def test_every_assignment_has_an_alternate():
    eng = make_engine()
    a = eng.assign(req(), datetime.date(2026, 8, 29))
    assert a.alternate is not None
    assert a.alternate != a.primary


def test_both_picks_are_in_stock():
    eng = make_engine()
    a = eng.assign(req(), datetime.date(2026, 8, 29))
    in_stock = {c.title for c in FULL_CATALOG if c.in_stock}
    assert a.primary in in_stock
    assert a.alternate in in_stock


def test_out_of_stock_coffee_is_never_assigned():
    """Honduras is tracked, policy deny, qty 0. It must never reach a label."""
    eng = make_engine()
    seen = set()
    for i in range(40):
        d = datetime.date(2026, 1, 5) + datetime.timedelta(days=14 * i)
        a = eng.assign_all([req(customer=f"c{i}", key=f"k{i}")], d)[0]
        seen.update({a.primary, a.alternate})
    assert "Honduras Marcala" not in seen


def test_decaf_never_enters_the_non_decaf_rotation():
    eng = make_engine()
    seen = set()
    for i in range(40):
        d = datetime.date(2026, 1, 5) + datetime.timedelta(days=14 * i)
        a = eng.assign_all([req(customer=f"c{i}", key=f"k{i}")], d)[0]
        seen.update({a.primary, a.alternate})
    assert "Colombia Sugarcane Decaf" not in seen


def test_micro_lot_pool_only_yields_micro_lots():
    eng = make_engine()
    a = eng.assign(req(pool=POOL_MICRO_LOT), datetime.date(2026, 8, 29))
    micro = {c.title for c in MICRO_POOL}
    assert a.primary in micro
    if a.alternate:
        assert a.alternate in micro


# --- the invariant that matters ------------------------------

def test_no_repeat_across_two_consecutive_cycles():
    hist = AssignmentHistory()
    eng = make_engine(history=hist)
    d1 = datetime.date(2026, 8, 3)
    d2 = datetime.date(2026, 8, 17)
    a1 = eng.assign_all([req(key="k1")], d1)[0]
    a2 = eng.assign_all([req(key="k2")], d2)[0]
    prev = {a1.primary, a1.alternate}
    assert a2.primary not in prev, f"{a2.primary} repeats from {prev}"
    assert a2.alternate not in prev, f"{a2.alternate} repeats from {prev}"


def test_weekly_subscriber_never_repeats_over_a_year():
    """
    The failure this replaced: a 14-day house cycle repeats on a weekly
    subscriber. 52 weekly deliveries, zero back-to-back repeats.
    """
    hist = AssignmentHistory()
    eng = make_engine(history=hist)
    start = datetime.date(2026, 1, 5)
    prev = set()
    for week in range(52):
        d = start + datetime.timedelta(days=7 * week)
        a = eng.assign_all([req(customer="weekly", key=f"w{week}")], d)[0]
        assert a.primary not in prev, f"week {week}: {a.primary} repeats {prev}"
        assert a.alternate not in prev, f"week {week}: alt {a.alternate} repeats {prev}"
        prev = {a.primary, a.alternate}


def test_biweekly_subscriber_never_repeats_over_a_year():
    hist = AssignmentHistory()
    eng = make_engine(history=hist)
    start = datetime.date(2026, 1, 5)
    prev = set()
    for i in range(26):
        d = start + datetime.timedelta(days=14 * i)
        a = eng.assign_all([req(customer="biweekly", key=f"b{i}")], d)[0]
        assert a.primary not in prev
        assert a.alternate not in prev
        prev = {a.primary, a.alternate}


def test_monthly_subscriber_never_repeats_over_two_years():
    hist = AssignmentHistory()
    eng = make_engine(history=hist)
    d = datetime.date(2026, 1, 5)
    prev = set()
    for i in range(24):
        a = eng.assign_all([req(customer="monthly", key=f"m{i}")], d)[0]
        assert a.primary not in prev
        assert a.alternate not in prev
        prev = {a.primary, a.alternate}
        d += datetime.timedelta(days=30)


def test_micro_lot_pool_of_two_still_alternates_strictly():
    """
    Only two micro lots in stock. A fresh PAIR is impossible, but the primary
    must still flip every cycle. This is the degradation ladder working.
    """
    hist = AssignmentHistory()
    eng = make_engine(catalog=MICRO_POOL, history=hist)
    d = datetime.date(2026, 1, 5)
    seen = []
    for i in range(8):
        a = eng.assign_all([req(customer="micro", key=f"ml{i}", pool=POOL_MICRO_LOT)], d)[0]
        seen.append(a.primary)
        d += datetime.timedelta(days=14)
    for i in range(1, len(seen)):
        assert seen[i] != seen[i - 1], f"micro lot repeated back to back at {i}: {seen}"


def test_single_coffee_pool_reports_the_repeat_loudly():
    hist = AssignmentHistory()
    eng = make_engine(catalog=[Coffee("Evening Blend")], history=hist)
    d = datetime.date(2026, 1, 5)
    a1 = eng.assign_all([req(key="s1")], d)[0]
    a2 = eng.assign_all([req(key="s2")], d + datetime.timedelta(days=14))[0]
    assert a1.primary == a2.primary == "Evening Blend"
    assert a2.alternate is None
    assert "repeat unavoidable" in a2.reason.lower()


def test_empty_pool_raises_rather_than_printing_a_wrong_label():
    eng = make_engine(catalog=[Coffee("Evening Blend", in_stock=False)])
    with pytest.raises(NoStockError):
        eng.assign(req(), datetime.date(2026, 8, 29))


# --- determinism and reprints --------------------------------------------

def test_engine_is_deterministic():
    a = make_engine().assign(req(), datetime.date(2026, 8, 29))
    b = make_engine().assign(req(), datetime.date(2026, 8, 29))
    assert (a.primary, a.alternate) == (b.primary, b.alternate)


def test_reprint_gives_the_identical_coffee():
    """A label reprinted later must match the label already on the bag."""
    hist = AssignmentHistory()
    eng = make_engine(history=hist)
    first = eng.assign_all([req(key="order-1:item-1")], datetime.date(2026, 8, 29))[0]
    later = eng.assign_all([req(key="order-1:item-1")], datetime.date(2026, 9, 12))[0]
    assert (later.primary, later.alternate) == (first.primary, first.alternate)
    assert later.date == first.date
    assert len(hist.records) == 1, "a reprint must not add a second history row"


def test_two_line_items_on_one_order_get_different_coffees():
    hist = AssignmentHistory()
    eng = make_engine(history=hist)
    out = eng.assign_all(
        [req(key="o1:i1"), req(key="o1:i2")],
        datetime.date(2026, 8, 29),
    )
    assert out[0].primary != out[1].primary


def test_house_rotation_keeps_most_customers_on_the_same_bucket():
    """Few buckets open: brand new customers in one cycle share the house pick."""
    eng = make_engine()
    d = datetime.date(2026, 8, 29)
    picks = {eng.assign(req(customer=f"new{i}", key=f"n{i}"), d).primary for i in range(10)}
    assert len(picks) == 1


# --- history persistence --------------------------------------------------

def test_history_round_trips_through_disk():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "data", "assignment_history.json")
        hist = AssignmentHistory(path=path)
        eng = make_engine(history=hist)
        a = eng.assign_all([req(key="k1")], datetime.date(2026, 8, 29))[0]
        hist.save()

        reloaded = AssignmentHistory.load(path)
        assert len(reloaded.records) == 1
        assert reloaded.by_key("k1")["primary"] == a.primary

        eng2 = make_engine(history=reloaded)
        b = eng2.assign_all([req(key="k2")], datetime.date(2026, 9, 12))[0]
        assert b.primary != a.primary
        assert b.primary != a.alternate


def test_corrupt_history_does_not_stop_label_printing():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "history.json")
        with open(path, "w") as fh:
            fh.write("{ this is not json")
        hist = AssignmentHistory.load(path)
        assert hist.records == []
        a = make_engine(history=hist).assign(req(), datetime.date(2026, 8, 29))
        assert a.primary


def test_cadence_detection_widens_window_for_weekly_customers():
    hist = AssignmentHistory()
    eng = make_engine(history=hist)
    d = datetime.date(2026, 1, 5)
    for i in range(4):
        eng.assign_all([req(customer="wk", key=f"c{i}")], d)
        d += datetime.timedelta(days=7)
    assert hist.cadence_days("wk") == 7.0
    assert eng._effective_lookback("wk") > eng._effective_lookback("brand-new")


# --- catalog building from real Shopify shapes ----------------------------

def test_untracked_oversellable_coffee_counts_as_in_stock():
    """Most variants are untracked with negative counts. Must stay in."""
    products = [{
        "title": "Midnight Dark Roast", "status": "active", "product_type": "All Coffee",
        "tags": "blend, Dark Roast",
        "variants": [{"inventory_management": None, "inventory_policy": "continue",
                      "inventory_quantity": -114}],
    }]
    cat = build_catalog(products, CFG)
    assert len(cat) == 1 and cat[0].in_stock is True


def test_tracked_deny_zero_quantity_counts_as_out_of_stock():
    """The Honduras shape: Shopify-tracked, policy deny, zero on hand."""
    products = [{
        "title": "Some Tracked Coffee", "status": "active", "product_type": "All Coffee",
        "tags": "Coffee, Single Origin",
        "variants": [{"inventory_management": "shopify", "inventory_policy": "deny",
                      "inventory_quantity": 0}],
    }]
    cat = build_catalog(products, CFG)
    assert len(cat) == 1
    assert cat[0].in_stock is False


def test_tracked_deny_with_stock_on_hand_counts_as_in_stock():
    products = [{
        "title": "Some Tracked Coffee", "status": "active", "product_type": "All Coffee",
        "tags": "Coffee",
        "variants": [{"inventory_management": "shopify", "inventory_policy": "deny",
                      "inventory_quantity": 7}],
    }]
    assert build_catalog(products, CFG)[0].in_stock is True


def test_config_exclude_list_drops_a_product_entirely():
    """Honduras is belt-and-braces excluded by title in rotation_config.json."""
    products = [{
        "title": "Honduras Marcala", "status": "active", "product_type": "All Coffee",
        "tags": "Coffee, Single Origin",
        "variants": [{"inventory_management": None, "inventory_policy": "continue"}],
    }]
    assert build_catalog(products, CFG) == []


def test_catalog_tags_micro_lot_and_decaf_correctly():
    products = [
        {"title": "Ember Reserve - Ethiopia Natural Process", "status": "active", "product_type": "All Coffee",
         "tags": "Rare Coffee, 90 Point Coffee, Light Roast",
         "variants": [{"inventory_management": None, "inventory_policy": "continue"}]},
        {"title": "Tidewater Reserve", "status": "active", "product_type": "All Coffee",
         "tags": "Micro Lot, Light Roast",
         "variants": [{"inventory_management": None, "inventory_policy": "continue"}]},
        {"title": "Colombia Sugarcane Decaf", "status": "active",
         "product_type": "All Coffee", "tags": "Decaf, Medium Roast",
         "variants": [{"inventory_management": None, "inventory_policy": "continue"}]},
    ]
    cat = {c.title: c for c in build_catalog(products, CFG)}
    assert cat["Ember Reserve - Ethiopia Natural Process"].pool() == POOL_MICRO_LOT
    assert cat["Colombia Sugarcane Decaf"].pool() == "decaf"
    # It is in exclude_titles and never enters a pool.
    assert "Tidewater Reserve" not in cat


def test_subscription_products_are_not_themselves_rotation_candidates():
    products = [{"title": "The Daily Rotation", "status": "active",
                 "product_type": "Coffee Subscription", "tags": "subscription",
                 "variants": [{"inventory_management": None}]}]
    assert build_catalog(products, CFG) == []


# --- line item classification against realistic product strings ----------------

@pytest.mark.parametrize("name,variant,expected", [
    ("The Daily Rotation - Rotating All Coffees (Non-Decaf) / Whole Bean",
     "Rotating All Coffees (Non-Decaf) / Whole Bean", POOL_STANDARD),
    ("The Daily Rotation - Rotating Micro Lot / Whole Bean",
     "Rotating Micro Lot / Whole Bean", POOL_MICRO_LOT),
    ("House Coffee Subscription - Rotating Roasters Choice - Rotating All Coffees (Non-Decaf) / Ground for Drip",
     "Rotating All Coffees (Non-Decaf) / Ground for Drip", POOL_STANDARD),
    ("The Origin Club: Micro Lot Rotation - Whole Bean", "Whole Bean", POOL_MICRO_LOT),
    ("The Origin Club: Coffee of the Month Club - Whole Bean", "Whole Bean", POOL_STANDARD),
    ("Midnight Dark Roast - Whole Bean", "Whole Bean", None),
    ("Costa Rica Tarrazu - 12 oz / Whole Bean", "12 oz / Whole Bean", None),
    ("Colombia Sugarcane Decaf - Ground for Auto Drip",
     "Ground for Auto Drip", None),
    ("Coffee Gift Card - $25.00", "$25.00", None),
])
def test_classify_real_line_items(name, variant, expected):
    assert classify_line_item(name, variant, CFG) == expected


@pytest.mark.parametrize("variant,name,expected", [
    ("Rotating All Coffees (Non-Decaf) / Whole Bean", "", "Whole Bean"),
    ("Rotating All Coffees (Non-Decaf) / Ground for Drip", "", "Ground Auto Drip"),
    ("Rotating All Coffees (Non-Decaf) / Ground for French Press", "", "French Press"),
    ("Ground for Auto Drip", "", "Ground Auto Drip"),
    ("12 oz / French Press", "", "French Press"),
    ("Whole Bean", "House Classic Espresso - Whole Bean", "Whole Bean"),
    ("Ground for French Press", "House Classic Espresso - Ground for French Press", "French Press"),
    ("$25.00", "Coffee Gift Card - $25.00", None),
])
def test_grind_extraction_on_real_variants(variant, name, expected):
    assert extract_grind(variant, name) == expected


@pytest.mark.parametrize("variant,expected", [
    ("12 oz / Whole Bean", "12 oz"),
    ("5 lb / Whole Bean", "5 lb"),
    ("5lb Whole Bean", "5 lb"),
    ("4oz Sampler", "4 oz"),
    ("Rotating All Coffees (Non-Decaf) / Whole Bean", "12 oz"),
])
def test_size_extraction(variant, expected):
    assert extract_size(variant, "") == expected


def test_product_label_is_shortened_for_the_sticker():
    long = ("House Coffee Subscription - Rotating Roasters Choice - "
            "Rotating All Coffees (Non-Decaf) / Whole Bean")
    assert clean_product_label(long) == "House Coffee Subscription"
    assert clean_product_label("The Daily Rotation - Rotating Micro Lot / Whole Bean") == "The Daily Rotation"


# --- this week's picks (config/this_week.json) ------------

from coffee_catalog import (  # noqa: E402
    read_this_week, week_is_stale, week_picks, resolve_week_picks, WEEK_LABELS,
)
from coffee_assignment import POOL_DECAF  # noqa: E402

EMBER = "Ember Reserve - Ethiopia Natural Process"
TIDEWATER = "Tidewater Reserve"


def test_weekly_pick_is_primary_for_everyone_in_the_pool():
    eng = make_engine()
    eng.weekly_picks = {POOL_MICRO_LOT: EMBER}
    d = datetime.date(2026, 9, 10)
    for cust in ("a", "b", "c"):
        a = eng.assign(req(customer=cust, key=f"wk-{cust}", pool=POOL_MICRO_LOT), d)
        assert a.primary == EMBER
        assert a.reason == "this week's pick"


def test_weekly_pick_alternate_is_a_different_in_stock_coffee():
    eng = make_engine()
    eng.weekly_picks = {POOL_STANDARD: "Evening Blend"}
    a = eng.assign(req(key="wk-alt"), datetime.date(2026, 9, 10))
    assert a.primary == "Evening Blend"
    assert a.alternate is not None
    assert a.alternate != "Evening Blend"
    assert a.alternate in {c.title for c in STANDARD_POOL}


def test_weekly_pick_does_not_touch_other_pools():
    eng = make_engine()
    eng.weekly_picks = {POOL_MICRO_LOT: EMBER}
    a = eng.assign(req(key="wk-std"), datetime.date(2026, 9, 10))
    assert a.primary in {c.title for c in STANDARD_POOL}
    assert a.reason == "house rotation"


def test_weekly_pick_skipped_when_customer_just_had_it():
    """A weekly subscriber must not get the coffee of the week twice running."""
    hist = AssignmentHistory()
    eng = make_engine(history=hist)
    eng.weekly_picks = {POOL_MICRO_LOT: EMBER}
    first = eng.assign_all([req(customer="weekly", key="w1", pool=POOL_MICRO_LOT)], datetime.date(2026, 9, 8))[0]
    assert first.primary == EMBER
    second = eng.assign_all([req(customer="weekly", key="w2", pool=POOL_MICRO_LOT)], datetime.date(2026, 9, 15))[0]
    assert second.primary != EMBER
    assert second.primary == TIDEWATER
    assert "skipped" in second.reason


def test_weekly_pick_out_of_stock_falls_back_to_house_rotation():
    eng = make_engine(catalog=STANDARD_POOL + [Coffee(EMBER, in_stock=False, is_micro_lot=True),
                                               Coffee(TIDEWATER, is_micro_lot=True)])
    eng.weekly_picks = {POOL_MICRO_LOT: EMBER}
    a = eng.assign(req(key="wk-oos", pool=POOL_MICRO_LOT), datetime.date(2026, 9, 10))
    assert a.primary == TIDEWATER
    assert a.reason != "this week's pick"


def test_weekly_pick_reprint_is_idempotent():
    hist = AssignmentHistory()
    eng = make_engine(history=hist)
    eng.weekly_picks = {POOL_STANDARD: "Garden Blend"}
    d = datetime.date(2026, 9, 10)
    a1 = eng.assign_all([req(key="same-key")], d)[0]
    eng.weekly_picks = {POOL_STANDARD: "Evening Blend"}   # the week changed underneath a reprint
    a2 = eng.assign_all([req(key="same-key")], d)[0]
    assert a1.primary == a2.primary == "Garden Blend"


def test_house_pick_preview_never_writes_history():
    hist = AssignmentHistory()
    eng = make_engine(history=hist)
    eng.weekly_picks = {POOL_MICRO_LOT: EMBER}
    primary, alternate, reason = eng.house_pick(POOL_MICRO_LOT, datetime.date(2026, 9, 10))
    assert primary == EMBER
    assert alternate == TIDEWATER
    assert hist.records == []


def _week_file(tmp_path, **kw):
    blob = {"week_of": "2026-09-07", "max_age_days": 10, "micro_lot": EMBER}
    blob.update(kw)
    p = os.path.join(tmp_path, "this_week.json")
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(blob, fh)
    return p


def test_week_picks_read_and_active(tmp_path):
    blob = read_this_week(_week_file(str(tmp_path)))
    assert not week_is_stale(blob, datetime.date(2026, 9, 10))
    assert week_picks(blob, datetime.date(2026, 9, 10)) == {POOL_MICRO_LOT: EMBER}


def test_week_picks_stale_file_is_ignored(tmp_path):
    blob = read_this_week(_week_file(str(tmp_path)))
    assert week_is_stale(blob, datetime.date(2026, 9, 25))
    assert week_picks(blob, datetime.date(2026, 9, 25)) == {}


def test_week_picks_future_file_is_not_active_yet(tmp_path):
    blob = read_this_week(_week_file(str(tmp_path), week_of="2026-09-14"))
    assert week_picks(blob, datetime.date(2026, 9, 10)) == {}


def test_week_picks_missing_file_is_empty(tmp_path):
    blob = read_this_week(os.path.join(str(tmp_path), "nope.json"))
    assert blob == {}
    assert week_picks(blob, datetime.date(2026, 9, 10)) == {}


def test_week_picks_null_values_mean_automatic(tmp_path):
    blob = read_this_week(_week_file(str(tmp_path), daily_rotation=None, decaf=""))
    assert week_picks(blob, datetime.date(2026, 9, 10)) == {POOL_MICRO_LOT: EMBER}


def test_resolve_accepts_exact_display_name_and_substring():
    resolved, unlisted, problems = resolve_week_picks(
        {POOL_MICRO_LOT: "ember", POOL_STANDARD: "Signature Blend", POOL_DECAF: "colombia decaf"},
        FULL_CATALOG, CFG,
    )
    assert problems == []
    assert resolved[POOL_MICRO_LOT] == EMBER
    assert resolved[POOL_STANDARD] == "House Signature Blend"
    assert resolved[POOL_DECAF] == "Colombia Sugarcane Decaf"


def test_resolve_rejects_wrong_pool_and_out_of_stock_but_keeps_unlisted():
    resolved, unlisted, problems = resolve_week_picks(
        {POOL_MICRO_LOT: "Evening Blend",                      # a standard coffee, not a micro lot
         POOL_STANDARD: "Honduras Marcala",      # out of stock
         POOL_DECAF: "Ethiopia Guji"},                  # roasted, not on Shopify yet
        FULL_CATALOG, CFG,
    )
    assert resolved == {POOL_DECAF: "Ethiopia Guji"}
    assert unlisted == ["Ethiopia Guji"]
    assert len(problems) == 3
    assert any("not a Micro Lot coffee" in p for p in problems)
    assert any("out of stock" in p for p in problems)
    assert any("not on Shopify yet" in p for p in problems)


def test_resolve_ambiguous_substring_is_reported():
    resolved, unlisted, problems = resolve_week_picks({POOL_STANDARD: "house"}, FULL_CATALOG, CFG)
    assert POOL_STANDARD not in resolved
    assert any("more than one" in p for p in problems)


# --- the six-slot Daily Rotation -------------------------

from coffee_assignment import RotationSlot  # noqa: E402
from coffee_catalog import rotation_slots_from_config, active_week, week_alternates, resolve_week_alternates  # noqa: E402

SLOTS = rotation_slots_from_config(CFG)
SLOT_CATALOG = STANDARD_POOL + [Coffee("Organic Origins"), Coffee("Guatemala Atitlan")] + MICRO_POOL + DECAF + OUT_OF_STOCK
EPOCH = datetime.date(2026, 9, 14)   # Monday, slot 1 = Midnight


def slot_engine(history=None, catalog=None):
    return CoffeeAssignmentEngine(
        catalog=catalog if catalog is not None else SLOT_CATALOG,
        history=history or AssignmentHistory(),
        cycle_days=7, cycle_epoch=EPOCH, lookback_cycles=2, rotation=SLOTS,
    )


def test_config_defines_six_slots_in_order():
    assert [s.name for s in SLOTS] == [
        "Midnight Dark Roast", "Single Origin", "Garden Blend",
        "House Signature Blend", "Seasonal", "Organic Origins",
    ]
    assert SLOTS[1].coffees == ("Costa Rica Tarrazu", "Ethiopia Yirgacheffe", "Guatemala Atitlan")


def test_house_pick_walks_the_slots_one_per_week():
    eng = slot_engine()
    weeks = [EPOCH + datetime.timedelta(days=7 * i) for i in range(6)]
    picks = [eng.house_pick(POOL_STANDARD, d)[0] for d in weeks]
    assert picks == ["Midnight Dark Roast", "Costa Rica Tarrazu", "Garden Blend",
                     "House Signature Blend", "Seasonal Blend", "Organic Origins"]


def test_single_origin_week_leads_with_a_different_origin_each_pass():
    eng = slot_engine()
    first = eng.house_pick(POOL_STANDARD, EPOCH + datetime.timedelta(days=7))[0]
    second = eng.house_pick(POOL_STANDARD, EPOCH + datetime.timedelta(days=7 + 42))[0]
    third = eng.house_pick(POOL_STANDARD, EPOCH + datetime.timedelta(days=7 + 84))[0]
    assert {first, second, third} == set(SLOTS[1].coffees)


def test_single_origin_backup_is_another_single_origin():
    eng = slot_engine()
    primary, alternate, reason = eng.house_pick(POOL_STANDARD, EPOCH + datetime.timedelta(days=7))
    assert primary in SLOTS[1].coffees and alternate in SLOTS[1].coffees and primary != alternate
    assert reason == "house rotation: Single Origin"


def test_espresso_and_solace_never_appear_in_the_automatic_rotation():
    eng = slot_engine()
    seen = set()
    for i in range(60):
        d = EPOCH + datetime.timedelta(days=7 * i)
        a = eng.assign_all([req(customer=f"c{i}", key=f"slot{i}")], d)[0]
        seen.update({a.primary, a.alternate})
    assert "House Classic Espresso" not in seen
    assert "Evening Blend" not in seen
    assert "Midnight Dark Roast" in seen and "Organic Origins" in seen


def test_slot_with_nothing_in_stock_is_skipped():
    cat = [c for c in SLOT_CATALOG if c.title != "Organic Origins"] + [Coffee("Organic Origins", in_stock=False)]
    eng = slot_engine(catalog=cat)
    d = EPOCH + datetime.timedelta(days=7 * 5)   # would be Organic Origins week
    assert eng.house_pick(POOL_STANDARD, d)[0] == "Midnight Dark Roast"


def test_weekly_subscriber_never_repeats_across_the_six_week_cycle():
    hist = AssignmentHistory()
    eng = slot_engine(history=hist)
    got = []
    for i in range(12):
        d = EPOCH + datetime.timedelta(days=7 * i)
        a = eng.assign_all([req(customer="weekly", key=f"wk{i}")], d)[0]
        got.append(a.primary)
    for prev, cur in zip(got, got[1:]):
        assert prev != cur, got


def test_unlisted_weekly_pick_prints_as_typed_with_explicit_backup():
    eng = CoffeeAssignmentEngine(
        catalog=SLOT_CATALOG, history=AssignmentHistory(), cycle_days=7, cycle_epoch=EPOCH,
        weekly_picks={POOL_MICRO_LOT: "Ethiopia Guji"}, unlisted_picks=["Ethiopia Guji"],
        weekly_alternates={POOL_MICRO_LOT: EMBER}, rotation=SLOTS,
    )
    a = eng.assign(req(key="banko", pool=POOL_MICRO_LOT), EPOCH)
    assert a.primary == "Ethiopia Guji"
    assert a.alternate == EMBER
    assert a.reason == "this week's pick"


def test_weekly_pick_explicit_backup_is_used_for_listed_coffee_too():
    eng = slot_engine()
    eng.weekly_picks = {POOL_MICRO_LOT: EMBER}
    eng.weekly_alternates = {POOL_MICRO_LOT: TIDEWATER}
    a = eng.assign(req(key="alt", pool=POOL_MICRO_LOT), EPOCH)
    assert (a.primary, a.alternate) == (EMBER, TIDEWATER)


def _weeks_file(tmp_path):
    blob = {"max_age_days": 10, "weeks": [
        {"week_of": "2026-09-07", "daily_rotation": "Seasonal Blend", "micro_lot": EMBER, "micro_lot_alternate": TIDEWATER},
        {"week_of": "2026-09-14", "micro_lot": "Ethiopia Guji", "micro_lot_alternate": EMBER},
    ]}
    p = os.path.join(str(tmp_path), "weeks.json")
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(blob, fh)
    return read_this_week(p)


def test_weeks_file_picks_the_entry_in_force(tmp_path):
    blob = _weeks_file(tmp_path)
    assert week_picks(blob, datetime.date(2026, 9, 10)) == {POOL_STANDARD: "Seasonal Blend", POOL_MICRO_LOT: EMBER}
    assert week_alternates(blob, datetime.date(2026, 9, 10)) == {POOL_MICRO_LOT: TIDEWATER}
    assert week_picks(blob, datetime.date(2026, 9, 16)) == {POOL_MICRO_LOT: "Ethiopia Guji"}
    assert week_alternates(blob, datetime.date(2026, 9, 16)) == {POOL_MICRO_LOT: EMBER}
    assert active_week(blob, datetime.date(2026, 9, 16))["week_of"] == "2026-09-14"


def test_weeks_file_goes_stale_after_max_age(tmp_path):
    blob = _weeks_file(tmp_path)
    assert week_picks(blob, datetime.date(2026, 10, 1)) == {}
    assert week_is_stale(blob, datetime.date(2026, 10, 1))


def test_backups_resolve_short_names_and_keep_unknown_as_typed():
    out = resolve_week_alternates({POOL_MICRO_LOT: "ember", POOL_STANDARD: "Mystery Roast"}, FULL_CATALOG, CFG)
    assert out == {POOL_MICRO_LOT: EMBER, POOL_STANDARD: "Mystery Roast"}


# --- cancelled / voided orders never get stickers ---------------------------

from shopify_connector import is_packable  # noqa: E402


def test_voided_or_cancelled_orders_are_not_packable():
    assert is_packable({"name": "ORD1", "financial_status": "paid", "cancelled_at": None})
    assert not is_packable({"name": "ORD3596", "financial_status": "voided", "cancelled_at": None})
    assert not is_packable({"name": "ORD2", "financial_status": "paid", "cancelled_at": "2026-09-01T00:00:00Z"})
    assert is_packable({"name": "ORD3"})  # missing fields = a normal order
