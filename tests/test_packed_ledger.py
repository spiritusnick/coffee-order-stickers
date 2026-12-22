import datetime as dt
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from packed_ledger import PackedLedger, waiting_line  # noqa: E402

MON, TUE = dt.date(2026, 10, 12), dt.date(2026, 10, 13)


def order(i, name="ORD1", bags=2):
    return {"id": i, "name": name, "customer": {"first_name": "Sam", "last_name": "O"},
            "line_items": [{"quantity": bags}]}


def test_bagged_yesterday_is_left_off_today(tmp_path):
    led = PackedLedger.load(str(tmp_path / "p.json"))
    a, b = order(1, "ORD1"), order(2, "ORD2")
    led.mark([a], MON); led.save()
    led = PackedLedger.load(str(tmp_path / "p.json"))
    fresh, waiting = led.split([a, b], TUE)
    assert [o["id"] for o in fresh] == [2] and [o["id"] for o in waiting] == [1]


def test_same_day_rerun_keeps_the_order(tmp_path):
    led = PackedLedger(str(tmp_path / "p.json"))
    a = order(1)
    led.mark([a], MON)
    fresh, waiting = led.split([a], MON)
    assert fresh == [a] and waiting == []


def test_delivered_order_drops_off(tmp_path):
    led = PackedLedger(str(tmp_path / "p.json"))
    led.mark([order(1), order(2)], MON)
    assert led.prune([order(2)]) == 1
    assert list(led.data) == ["2"]


def test_mark_keeps_first_bag_date(tmp_path):
    led = PackedLedger(str(tmp_path / "p.json"))
    led.mark([order(1)], MON); led.mark([order(1)], TUE)
    assert led.packed_on(order(1)) == MON.isoformat()


def test_waiting_line_reads_well():
    assert waiting_line(order(1, "ORD3785", 3), MON.isoformat()) == "ORD3785 Sam O (3 bags, bagged Mon 10/12)"


def test_missing_or_corrupt_file_is_empty(tmp_path):
    p = tmp_path / "p.json"; p.write_text("not json")
    assert PackedLedger.load(str(p)).data == {}
