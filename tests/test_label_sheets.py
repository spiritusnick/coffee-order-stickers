import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import label_sheets as ls  # noqa: E402
from reportlab.lib.units import inch  # noqa: E402


def test_avery_5160_geometry_matches_published_spec():
    cells = list(ls.cells("5160"))
    assert len(cells) == 30
    x, y, w, h = cells[0]
    assert abs(x - 0.1875 * inch) < 1e-6 and abs(w - 2.625 * inch) < 1e-6 and abs(h - 1 * inch) < 1e-6
    assert abs((11 * inch - (y + h)) - 0.5 * inch) < 1e-6          # 1/2" top margin
    last = cells[-1]
    assert abs(last[0] + last[2] - (8.5 * inch - 0.1875 * inch)) < 1e-6   # right margin mirrors left
    assert abs(last[1] - 0.5 * inch) < 1e-6                           # bottom margin 1/2"


def test_avery_5163_geometry_fills_the_sheet():
    cells = list(ls.cells("5163"))
    assert len(cells) == 10
    x, y, w, h = cells[-1]
    assert abs(x + w - (8.5 * inch - 0.15625 * inch)) < 1e-6 and abs(y - 0.5 * inch) < 1e-6


def test_upc_check_digit_and_normalize():
    assert ls.normalize_upc("01234567890") == "012345678905"
    assert ls.normalize_upc("00012345678905") == "012345678905"
    try:
        ls.normalize_upc("012345678904"); assert False
    except ValueError:
        pass


def test_every_mapped_upc_is_valid():
    for name, code in ls.load_upcs()["by_name"].items():
        assert ls.normalize_upc(code) == code, name


def test_lookup_ignores_case():
    assert ls.upc_for("house drip whole bean 12oz") == "012345678905"


def test_sheets_render(tmp_path):
    out = ls.upc_sheet("012345678905", 33, start=4, caption="House Drip", out=str(tmp_path / "u.pdf"))
    assert os.path.getsize(out) > 1000
    mixed = ls.upc_mixed([("012345678905", 12, "House Drip"), ("036000291452", 6, "Classic Espresso")], out=str(tmp_path / "m.pdf"))
    cal = ls.calibration_page(out=str(tmp_path / "c.pdf"))
    assert os.path.getsize(mixed) > 1000 and os.path.getsize(cal) > 1000
