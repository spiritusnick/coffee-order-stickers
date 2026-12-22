"""
Print today's fulfillment stickers.

    python src/main.py --demo            made-up orders, no accounts needed
    python src/main.py                   live orders from Shopify (needs .env)
    python src/main.py --date 2026-03-02 pretend it is another day
"""
import argparse
import datetime as dt
import json
import os
import sys

from dotenv import load_dotenv

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
load_dotenv(os.path.join(REPO, ".env"))   # before the imports below read settings

from coffee_assignment import AssignmentHistory, CoffeeAssignmentEngine
from coffee_catalog import (
    build_catalog, catalog_summary, load_config, read_this_week, resolve_week_alternates,
    resolve_week_picks, rotation_slots_from_config, week_alternates, week_picks,
)
from order_processor import OrderProcessor
from packed_ledger import PackedLedger, waiting_line
from pdf_generator import PDFGenerator


def load_demo():
    with open(os.path.join(REPO, "demo", "store.json"), encoding="utf-8") as fh:
        blob = json.load(fh)
    return blob["orders"], blob["products"]


def load_live(days_back):
    from shopify_connector import ShopifyConnector
    shop = ShopifyConnector()
    try:
        return shop.filter_orders(shop.get_unfulfilled_orders(days_back)), shop.get_active_products()
    finally:
        shop.close()


def build_engine(products, history, config, today):
    catalog = build_catalog(products, config)
    print(catalog_summary(catalog))
    week = read_this_week()
    picks, unlisted, problems = resolve_week_picks(week_picks(week, today), catalog, config)
    for problem in problems:
        print(f"  [NOTE] {problem}")
    return CoffeeAssignmentEngine(
        catalog=catalog,
        history=history,
        cycle_days=config["cycle_days"],
        cycle_epoch=dt.date.fromisoformat(config["cycle_epoch"]),
        lookback_cycles=config["history_lookback_cycles"],
        weekly_picks=picks,
        weekly_alternates=resolve_week_alternates(week_alternates(week, today), catalog, config),
        unlisted_picks=unlisted,
        rotation=rotation_slots_from_config(config),
    )


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--date", type=dt.date.fromisoformat, default=dt.date.today())
    ap.add_argument("--days", type=int, default=10, help="how far back to look for orders")
    a = ap.parse_args(argv)

    # The demo keeps its own files, so it can never touch real history.
    data = os.path.join(REPO, "data", "demo" if a.demo else "live")
    out = os.path.join(REPO, "output")
    os.makedirs(out, exist_ok=True)

    orders, products = load_demo() if a.demo else load_live(a.days)
    config = load_config()
    history = AssignmentHistory.load(os.path.join(data, "assignment_history.json"))
    ledger = PackedLedger.load(os.path.join(data, "packed_orders.json"))

    ledger.prune(orders)
    to_bag, waiting = ledger.split(orders, a.date)
    for order in waiting:
        print(f"  Already bagged: {waiting_line(order, ledger.packed_on(order))}")
    if not to_bag:
        print("Nothing to bag today.")
        ledger.save()
        return 0

    engine = build_engine(products, history, config, a.date)
    stickers = OrderProcessor(engine=engine, config=config, run_date=a.date).create_stickers_from_orders(to_bag)
    if not stickers:
        print("Nothing to print.")
        return 0
    pdf = PDFGenerator(output_dir=out).generate_pdf(stickers, f"stickers-{a.date.isoformat()}.pdf")

    # Save only after the PDF exists, so a failed run is simply run again.
    ledger.mark(to_bag, a.date)
    ledger.save()
    history.save()
    print(f"Print {pdf} on Avery 5160 at 100% scale.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
