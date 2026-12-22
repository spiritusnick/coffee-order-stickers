"""
PDF Generator Module

Generates printable PDFs using Avery 5160 template format.
Formats stickers with customer info, address, and product details.
"""

from datetime import datetime
from typing import List, Optional
from reportlab.lib.pagesizes import letter
from reportlab.lib.units import inch
from reportlab.pdfgen import canvas
from reportlab.lib.colors import HexColor
from order_processor import StickerData
from coffee_catalog import extract_grind, clean_product_label, load_config


# Grind types to look for in variant info
GRIND_TYPES = [
    "Whole Bean",
    "Ground for Auto Drip",
    "Ground Auto Drip",
    "Auto Drip",
    "Ground for Drip",
    "French Press",
    "Ground for French Press",
    "Ground for Espresso",
    "Espresso",
]


def extract_grind_type(variant_info: str, product_name: str) -> Optional[str]:
    """
    Extract grind type from variant info or product name.

    Args:
        variant_info: The variant info string (e.g., "Rotating All Coffees / Whole Bean")
        product_name: The product name (may contain grind type)

    Returns:
        The grind type if found, None otherwise
    """
    # Check variant_info first (case-insensitive)
    text_to_check = f"{variant_info} {product_name}".lower()

    for grind in GRIND_TYPES:
        if grind.lower() in text_to_check:
            # Return normalized grind type
            if "whole bean" in grind.lower():
                return "Whole Bean"
            elif "french press" in grind.lower():
                return "French Press"
            elif "auto drip" in grind.lower() or "for drip" in grind.lower():
                return "Ground Auto Drip"
            elif "espresso" in grind.lower():
                return "Ground Espresso"
            return grind

    return None


def is_micro_lot_subscription(variant_info: str, product_name: str) -> bool:
    """
    Check if this is a Micro Lot subscription (vs regular Roasters Choice).

    Args:
        variant_info: The variant info string
        product_name: The product name

    Returns:
        True if this is a Micro Lot subscription
    """
    text_to_check = f"{variant_info} {product_name}".lower()
    return "micro lot" in text_to_check or "microlot" in text_to_check


# Avery 5160 Specifications
AVERY_5160 = {
    'page_width': 8.5 * inch,
    'page_height': 11 * inch,
    'label_width': 2.625 * inch,
    'label_height': 1.0 * inch,
    'columns': 3,
    'rows': 10,
    'top_margin': 0.5 * inch,
    'left_margin': 0.1875 * inch,
    'column_gap': 0.125 * inch,
    'row_gap': 0.0 * inch,
}


class PDFGenerator:
    """Generates PDF files with Avery 5160 label format."""

    def __init__(self, output_dir: str = "output"):
        """
        Initialize PDF generator.

        Args:
            output_dir: Directory to save PDFs
        """
        self.output_dir = output_dir
        self.spec = AVERY_5160
        try:
            self._config = load_config()
        except (OSError, ValueError) as exc:
            print(f"  [WARNING] Could not load rotation config ({exc}); using full coffee names.")
            self._config = {}

    def generate_pdf(self, stickers: List[StickerData], filename: str = None) -> str:
        """
        Generate PDF from sticker data.

        Args:
            stickers: List of StickerData objects
            filename: Optional filename (defaults to fulfillment-stickers-YYYY-MM-DD.pdf)

        Returns:
            Path to generated PDF file
        """
        if not filename:
            date_str = datetime.now().strftime('%Y-%m-%d')
            filename = f"fulfillment-stickers-{date_str}.pdf"

        filepath = f"{self.output_dir}/{filename}"

        # Create canvas
        c = canvas.Canvas(filepath, pagesize=letter)

        # Draw stickers
        self._draw_stickers(c, stickers)

        # Save PDF
        c.save()

        print(f"[OK] PDF generated: {filepath}")
        print(f"  Total stickers: {len(stickers)}")
        print(f"  Pages: {(len(stickers) - 1) // 30 + 1}")

        return filepath

    def _draw_stickers(self, c: canvas.Canvas, stickers: List[StickerData]):
        """
        Draw all stickers on PDF canvas.

        Args:
            c: ReportLab canvas
            stickers: List of StickerData objects
        """
        labels_per_page = self.spec['columns'] * self.spec['rows']

        for idx, sticker in enumerate(stickers):
            # Calculate position
            page_num = idx // labels_per_page
            position_on_page = idx % labels_per_page

            # Start new page if needed
            if idx > 0 and position_on_page == 0:
                c.showPage()

            # Calculate row and column
            row = position_on_page // self.spec['columns']
            col = position_on_page % self.spec['columns']

            # Calculate x, y coordinates (bottom-left of label)
            x = (self.spec['left_margin'] +
                 col * (self.spec['label_width'] + self.spec['column_gap']))

            # Y coordinate: start from top of page, go down
            y = (self.spec['page_height'] -
                 self.spec['top_margin'] -
                 row * (self.spec['label_height'] + self.spec['row_gap']) -
                 self.spec['label_height'])

            # Draw single sticker
            self._draw_single_sticker(c, sticker, x, y)

    def _draw_single_sticker(self, c: canvas.Canvas, sticker: StickerData, x: float, y: float):
        """
        Draw a single sticker at specified position.

        Layout is unchanged for a normal named-coffee order. For a rotating
        Roaster's Choice subscription the product line is replaced by the two
        lines a packer actually needs:

            USE: Evening Blend
            or:  Garden Blend

        so nobody has to read "rotating subscription" and guess, and nobody has
        to check the paper sheet on the wall.
        """
        label_w = self.spec['label_width']
        text_y = y + self.spec["label_height"] - 0.15 * inch
        line_height = 0.145 * inch
        left_margin = 0.05 * inch
        usable = label_w - (2 * left_margin)

        c.setFont("Helvetica", 10)
        c.setFillColor(HexColor('#000000'))

        is_micro_lot = is_micro_lot_subscription(sticker.variant_info or "", sticker.product_name)
        is_pickup = getattr(sticker, 'is_pickup', False)

        # ---- line 1: routing flag -------------------------------------
        if sticker.requires_shipping:
            c.setFont("Helvetica-Bold", 10)
            c.setFillColor(HexColor('#CC0000'))
            c.drawString(x + left_margin, text_y, "**SHIP**")
            if is_micro_lot:
                c.setFillColor(HexColor('#6600AA'))
                c.drawString(x + left_margin + 0.6 * inch, text_y, "MICRO LOT")
            c.setFillColor(HexColor('#000000'))
            text_y -= line_height
        elif is_pickup:
            c.setFont("Helvetica-Bold", 10)
            c.setFillColor(HexColor('#006600'))
            c.drawString(x + left_margin, text_y, "** PICKUP **")
            if is_micro_lot:
                c.setFillColor(HexColor('#6600AA'))
                c.drawString(x + left_margin + 0.7 * inch, text_y, "MICRO LOT")
            c.setFillColor(HexColor('#000000'))
            text_y -= line_height
        elif is_micro_lot:
            c.setFont("Helvetica-Bold", 10)
            c.setFillColor(HexColor('#6600AA'))
            c.drawString(x + left_margin, text_y, "** MICRO LOT **")
            c.setFillColor(HexColor('#000000'))
            text_y -= line_height

        # ---- line 2: customer + n/N -----------------------------------
        count_text = f"{sticker.sticker_number}/{sticker.total_for_address}"
        c.setFont("Helvetica-Bold", 10)
        count_width = c.stringWidth(count_text, "Helvetica-Bold", 10)
        c.drawString(x + label_w - count_width - 0.05 * inch, text_y, count_text)
        c.setFont("Helvetica", 10)
        self._fit(c, sticker.customer_name, x + left_margin, text_y,
                  usable - count_width - 0.04 * inch, "Helvetica", 10)
        text_y -= line_height

        # ---- line 3: address ------------------------------------------
        address_text = f"{sticker.address_line1} {sticker.city}".strip()
        self._fit(c, address_text, x + left_margin, text_y, usable, "Helvetica", 10)
        text_y -= line_height

        if getattr(sticker, 'is_rotating', False) and getattr(sticker, 'assigned_coffee', None):
            # ---- ROTATING SUBSCRIPTION: name the coffee ----------------
            primary = self._display_name(sticker.assigned_coffee)
            c.setFillColor(HexColor('#000000'))
            self._fit(c, f"USE: {primary}", x + left_margin, text_y, usable,
                      "Helvetica-Bold", 10, min_size=7)
            text_y -= line_height

            alternate = getattr(sticker, 'alternate_coffee', None)
            if alternate:
                c.setFillColor(HexColor('#444444'))
                self._fit(c, f"or:  {self._display_name(alternate)}",
                          x + left_margin, text_y, usable, "Helvetica", 9, min_size=6.5)
                c.setFillColor(HexColor('#000000'))
                text_y -= line_height

            # ---- final line: grind, size, which subscription ------------
            bits = [b for b in (sticker.grind, sticker.size) if b]
            sub = clean_product_label(sticker.product_name)
            tail = " / ".join(bits)
            c.setFont("Helvetica-Bold", 9)
            self._fit(c, tail, x + left_margin, text_y, usable, "Helvetica-Bold", 9, min_size=7)
            if sub:
                c.setFont("Helvetica", 6.5)
                c.setFillColor(HexColor('#666666'))
                w = c.stringWidth(sub, "Helvetica", 6.5)
                if w < usable * 0.55:
                    c.drawString(x + label_w - w - 0.05 * inch, text_y, sub)
                c.setFillColor(HexColor('#000000'))
        else:
            # ---- NORMAL ORDER: same layout, but shrink-to-fit instead of
            # chopping the name at 37 characters, so "Ethiopia Yirgacheffe
            # Lucent - 12 oz / Whole Bean" stays readable.
            product_line = f"{sticker.quantity}- {sticker.product_name}"
            self._fit(c, product_line, x + left_margin, text_y, usable,
                      "Helvetica", 10, min_size=7.5)
            text_y -= line_height * 0.95

            grind_type = getattr(sticker, 'grind', None) or extract_grind(
                sticker.variant_info or "", sticker.product_name
            )
            bits = [b for b in (grind_type, getattr(sticker, 'size', '')) if b]
            if bits:
                self._fit(c, " / ".join(bits), x + left_margin, text_y, usable,
                          "Helvetica-Bold", 10, min_size=7)

    # ------------------------------------------------------------------
    # text helpers
    # ------------------------------------------------------------------

    def _display_name(self, coffee: str) -> str:
        """Short sticker name for a coffee; history keeps the full Shopify title."""
        names = (self._config.get('display_names') or {})
        return names.get(coffee, coffee)

    @staticmethod
    def _fit(c: canvas.Canvas, text: str, x: float, y: float, max_width: float,
             font: str = "Helvetica", size: float = 10, min_size: float = 6.5):
        """
        Draw text, shrinking the font until it fits the label, then truncating.
        Avery 5160 is only 2.625in wide and coffee names are long; silently
        running off the edge of the label would be worse than a smaller font.
        """
        if not text:
            return
        s = size
        while s > min_size and c.stringWidth(text, font, s) > max_width:
            s -= 0.25
        if c.stringWidth(text, font, s) > max_width:
            while text and c.stringWidth(text + "\u2026", font, s) > max_width:
                text = text[:-1]
            text = text + "\u2026"
        c.setFont(font, s)
        c.drawString(x, y, text)
        c.setFont(font, size)

