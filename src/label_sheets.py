"""
Avery label sheets drawn at Avery's exact published geometry, so they line up when printed true size.

    python src/label_sheets.py upc --name "House Drip" --count 12 [--start 4]
    python src/label_sheets.py upc --code 012345678905 --count 30
    python src/label_sheets.py calibrate
    python src/label_sheets.py list

Why this exists: labels made in a web designer never lined up, and whole pages of UPC stickers got printed
and lost. Here every sheet is generated to the 1/1000 inch, prints exactly the number of labels needed (one
per bag), and can start at any position on a partly used sheet. Print at 100% / "actual size".

Sheets:
  5160  UPC labels, 1" x 2-5/8", 30 per sheet (3 x 10)
  5163  coffee labels, 2" x 4", 10 per sheet (2 x 5)
"""
import argparse
import datetime as dt
import json
import os
import sys

from reportlab.graphics import renderPDF
from reportlab.graphics.barcode import createBarcodeDrawing
from reportlab.lib.pagesizes import letter
from reportlab.lib.units import inch, mm
from reportlab.pdfgen import canvas

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UPC_PATH = os.path.join(REPO, "config", "upc.json")
LOCAL_UPC = os.path.join(REPO, "data", "upc_local.json")   # additions made on the packing PC, not in git
OUTPUT_DIR = os.path.join(REPO, "output")

# Avery published layouts, inches. left/top = distance from the paper edge to the first label.
AVERY = {
    "5160": {"cols": 3, "rows": 10, "w": 2.625, "h": 1.0, "left": 0.1875, "top": 0.5, "hpitch": 2.75, "vpitch": 1.0},
    "5163": {"cols": 2, "rows": 5, "w": 4.0, "h": 2.0, "left": 0.15625, "top": 0.5, "hpitch": 4.1875, "vpitch": 2.0},
}


def cells(sheet: str):
    """Yield (x, y, w, h) in points for every label, reading order, reportlab origin bottom left."""
    g = AVERY[sheet]
    _, page_h = letter
    for r in range(g["rows"]):
        for c in range(g["cols"]):
            x = (g["left"] + c * g["hpitch"]) * inch
            y = page_h - (g["top"] + r * g["vpitch"] + g["h"]) * inch
            yield x, y, g["w"] * inch, g["h"] * inch


def upc_check_digit(eleven: str) -> str:
    odd = sum(int(d) for d in eleven[0::2])
    even = sum(int(d) for d in eleven[1::2])
    return str((10 - (odd * 3 + even) % 10) % 10)


def normalize_upc(code: str) -> str:
    digits = "".join(ch for ch in str(code) if ch.isdigit())
    if len(digits) == 14 and digits.startswith("00"):
        digits = digits[2:]
    if len(digits) == 11:
        digits += upc_check_digit(digits)
    if len(digits) != 12 or upc_check_digit(digits[:11]) != digits[11]:
        raise ValueError(f"not a valid UPC-A: {code}")
    return digits


def load_upcs() -> dict:
    with open(UPC_PATH, encoding="utf-8") as fh:
        return json.load(fh)


def local_upcs() -> dict:
    try:
        with open(LOCAL_UPC, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def set_local_upc(name: str, code: str) -> str:
    code = normalize_upc(code)
    data = local_upcs(); data[name] = code
    os.makedirs(os.path.dirname(LOCAL_UPC), exist_ok=True)
    with open(LOCAL_UPC, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1, sort_keys=True)
    return code


def upc_for(name: str) -> str:
    """Coffee name (as the packing bench says it) -> UPC, via config/upc.json "by_name" plus local additions."""
    by_name = {k.lower(): v for k, v in {**load_upcs().get("by_name", {}), **local_upcs()}.items()}
    code = by_name.get(name.strip().lower())
    if not code:
        raise KeyError(f"No UPC set for '{name}'. Add it to config/upc.json under by_name.")
    return normalize_upc(code)


def draw_upc(c: canvas.Canvas, code: str, x: float, y: float, w: float, h: float, caption: str = "") -> None:
    code = normalize_upc(code)
    pad_x, pad_top = 0.12 * inch, (0.16 * inch if caption else 0.08 * inch)
    d = createBarcodeDrawing("UPCA", value=code[:11], barHeight=h - pad_top - 0.30 * inch, humanReadable=True)
    scale = min((w - 2 * pad_x) / d.width, (h - pad_top - 0.06 * inch) / d.height)
    d.scale(scale, scale)
    dw, dh = d.width * scale, d.height * scale
    renderPDF.draw(d, c, x + (w - dw) / 2, y + 0.05 * inch + (h - pad_top - 0.05 * inch - dh) / 2)
    if caption:
        c.setFont("Helvetica", 6.5)
        c.drawCentredString(x + w / 2, y + h - 0.12 * inch, caption[:42])


def upc_sheet(code: str, count: int, start: int = 1, caption: str = "", out: str = None) -> str:
    """count labels of one UPC on Avery 5160, beginning at label position start (1-30), spilling onto more sheets."""
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    code = normalize_upc(code)
    out = out or os.path.join(OUTPUT_DIR, f"upc-{code}-{count}x-{dt.date.today().isoformat()}.pdf")
    c = canvas.Canvas(out, pagesize=letter)
    pos, left = max(1, min(30, start)) - 1, count
    while left > 0:
        grid = list(cells("5160"))
        while pos < 30 and left > 0:
            draw_upc(c, code, *grid[pos], caption=caption)
            pos, left = pos + 1, left - 1
        c.showPage()
        pos = 0
    c.save()
    return out


def upc_mixed(items, start: int = 1, out: str = None) -> str:
    """items: [(code, count, caption)] all on one run of 5160 sheets, in order."""
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    out = out or os.path.join(OUTPUT_DIR, f"upc-labels-{dt.datetime.now().strftime('%Y-%m-%d-%H%M')}.pdf")
    c = canvas.Canvas(out, pagesize=letter)
    pos = max(1, min(30, start)) - 1
    grid = list(cells("5160"))
    for code, count, caption in items:
        for _ in range(count):
            if pos == 30:
                c.showPage(); pos = 0
            draw_upc(c, code, *grid[pos], caption=caption)
            pos += 1
    c.showPage(); c.save()
    return out


def calibration_page(out: str = None) -> str:
    """Two pages: label outlines for 5160 and 5163 plus rulers 1.000 in from the top and left paper edges."""
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    out = out or os.path.join(OUTPUT_DIR, "label-calibration.pdf")
    c = canvas.Canvas(out, pagesize=letter)
    pw, ph = letter
    for sheet in ("5160", "5163"):
        c.setLineWidth(0.4)
        for x, y, w, h in cells(sheet):
            c.rect(x, y, w, h)
        c.setLineWidth(0.8)
        c.line(1 * inch, ph - 0.25 * inch, 1 * inch, ph - 3 * inch)        # vertical line 1.000" from left edge
        c.line(0.25 * inch, ph - 1 * inch, 3 * inch, ph - 1 * inch)        # horizontal line 1.000" from top edge
        for i in range(0, 31):                                             # mm ticks either side of each line
            t = 1.5 if i % 5 else 3
            c.line(1 * inch + (i - 15) * mm, ph - 1.6 * inch, 1 * inch + (i - 15) * mm, ph - 1.6 * inch - t * mm)
            c.line(0.6 * inch, ph - 1 * inch + (i - 15) * mm, 0.6 * inch + t * mm, ph - 1 * inch + (i - 15) * mm)
        c.setFont("Helvetica-Bold", 11)
        c.drawString(1.2 * inch, ph - 3.4 * inch, f"CALIBRATION, Avery {sheet}. Print on plain paper from the drawer you use for labels.")
        c.setFont("Helvetica", 10)
        lines = [
            "1. With a ruler, measure from the LEFT paper edge to the long vertical line. It should be exactly 25.4 mm.",
            "2. Measure from the TOP paper edge to the long horizontal line. It should be exactly 25.4 mm.",
            "3. If either number is off, enter the difference as the page offset in your printer driver.",
            "4. Check: hold this page over a blank Avery sheet against a window. The boxes should sit on the labels.",
            "Crooked (tilted) instead of shifted: snug both paper guides against the stack; feed labels from the bypass tray.",
        ]
        y = ph - 3.7 * inch
        for ln in lines:
            c.drawString(1.2 * inch, y, ln); y -= 0.2 * inch
        c.showPage()
    c.save()
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("upc")
    p.add_argument("--name"); p.add_argument("--code"); p.add_argument("--count", type=int, required=True)
    p.add_argument("--start", type=int, default=1)
    sub.add_parser("calibrate")
    sub.add_parser("list")
    a = ap.parse_args()
    if a.cmd == "list":
        data = load_upcs()
        for name, code in sorted(data.get("by_name", {}).items()):
            print(f"{name:<34} {code}")
        return 0
    if a.cmd == "calibrate":
        pdf = calibration_page()
    else:
        if not (a.name or a.code):
            ap.error("give --name or --code")
        code = normalize_upc(a.code) if a.code else upc_for(a.name)
        pdf = upc_sheet(code, a.count, a.start, caption=a.name or "")
    print(f"PDF {pdf}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
