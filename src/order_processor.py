"""
Order Processor Module

Processes Shopify orders and creates sticker data structures.
Implements business logic for:
- One sticker per line item
- Local delivery vs shipping determination
- Sticker data formatting
"""

import datetime
import os
from typing import List, Dict, Any, Optional, Sequence
from dataclasses import dataclass

from coffee_assignment import (
    AssignmentRequest,
    CoffeeAssignmentEngine,
    NoStockError,
)
from coffee_catalog import (
    classify_line_item,
    clean_product_label,
    extract_grind,
    extract_size,
    load_config,
)


# Towns close enough to hand deliver. Everything else is flagged SHIP.
# Override with LOCAL_CITIES="Town A,Town B" and STORE_CITY="Town A".
LOCAL_DELIVERY_CITIES = [
    c.strip() for c in os.getenv("LOCAL_CITIES", "Springfield,Shelbyville").split(",") if c.strip()
]
STORE_CITY = os.getenv("STORE_CITY", "Springfield")


@dataclass
class StickerData:
    """Data structure for a single sticker."""
    order_name: str
    customer_name: str
    address_line1: str
    address_line2: str
    city: str
    state: str
    zip_code: str
    quantity: int
    product_name: str
    variant_info: str
    requires_shipping: bool  # True if needs "SHIP" label
    is_pickup: bool = False  # True if pickup in store order
    sticker_number: int = 1  # Which sticker for this address (1, 2, 3...)
    total_for_address: int = 1  # Total stickers for this address

    # --- Roaster's Choice assignment ---
    # For a rotating subscription the packer cannot tell which bag to fill from
    # the product name alone, so we resolve it to a real coffee here.
    is_rotating: bool = False
    assigned_coffee: Optional[str] = None    # PRIMARY - fill this one
    alternate_coffee: Optional[str] = None   # backup if the primary bucket is low
    grind: Optional[str] = None              # Whole Bean / Ground Auto Drip / French Press / Ground Espresso
    size: str = ""                           # 12 oz, 5 lb, ...
    line_key: str = ""                       # stable idempotency key for reprints
    rotation_pool: str = ""                  # standard / micro_lot / decaf
    customer_id: str = ""                    # Shopify customer id, keys the history
    assignment_reason: str = ""              # why this coffee: house rotation / this week's pick / skipped / reprint



class OrderProcessor:
    """Processes orders and generates sticker data."""

    def __init__(
        self,
        local_cities: List[str] = None,
        engine: Optional[CoffeeAssignmentEngine] = None,
        config: dict = None,
        run_date: Optional[datetime.date] = None,
    ):
        """
        Initialize processor.

        Args:
            local_cities: List of local delivery city names (optional)
            engine: CoffeeAssignmentEngine used to name a real coffee for every
                rotating / Roaster's Choice line item. If None, rotating items
                fall back to the old behaviour (product name only) and a loud
                warning is printed.
            config: rotation config dict (defaults to config/rotation_config.json)
            run_date: date the labels are being generated for (defaults to today)
        """
        self.local_cities = [city.lower() for city in (local_cities or LOCAL_DELIVERY_CITIES)]
        self.engine = engine
        self.config = config if config is not None else load_config()
        self.run_date = run_date or datetime.date.today()
        self.unassigned: List[str] = []

    def is_local_delivery(self, city: str) -> bool:
        """
        Check if city qualifies for local delivery.

        Args:
            city: City name from shipping address

        Returns:
            True if local delivery, False if requires shipping
        """
        if not city:
            return False
        return city.lower().strip() in self.local_cities

    def create_stickers_from_orders(self, orders: List[Dict[str, Any]]) -> List[StickerData]:
        """
        Convert orders to sticker data structures.
        Creates ONE sticker per unit (quantity 2 = 2 stickers).

        Args:
            orders: List of order dictionaries from Shopify

        Returns:
            List of StickerData objects (one per unit)
        """
        stickers = []

        for order in orders:
            order_stickers = self._process_single_order(order)
            stickers.extend(order_stickers)

        # Resolve every "rotating / Roaster's Choice" sticker to a real coffee.
        self._assign_rotating_coffees(stickers)

        # Calculate sticker numbers per address (e.g., 1/4, 2/4, 3/4, 4/4)
        self._calculate_sticker_numbers(stickers)

        return stickers

    def _assign_rotating_coffees(self, stickers: List[StickerData]):
        """
        Give every rotating line item a named PRIMARY coffee and one ALTERNATE.

        All units of the same line item share one assignment (same line_key), so
        two bags of the same subscription carry the same coffee and a reprint
        matches the label already on the bag.
        """
        rotating = [s for s in stickers if s.is_rotating]
        if not rotating:
            return

        if self.engine is None:
            self.unassigned = [s.order_name for s in rotating]
            print(f"  [WARNING] {len(rotating)} rotating line item(s) but no assignment engine.")
            print(f"  [WARNING] Those stickers will NOT name a coffee. Packers cannot fill them.")
            return

        # One request per distinct line item, in a stable order.
        seen = {}
        requests = []
        for s in rotating:
            if s.line_key in seen:
                continue
            seen[s.line_key] = True
            requests.append(
                AssignmentRequest(
                    key=s.line_key,
                    customer_id=s.customer_id or f"name:{s.customer_name}",
                    customer_name=s.customer_name,
                    pool=s.rotation_pool,
                    order_name=s.order_name,
                )
            )
        requests.sort(key=lambda r: r.key)

        results = {}
        for request in requests:
            try:
                assignment = self.engine.assign_all([request], self.run_date)[0]
                results[request.key] = assignment
            except NoStockError as exc:
                print(f"  [ERROR] {exc}")
                self.unassigned.append(request.order_name)

        for s in stickers:
            assignment = results.get(s.line_key) if s.is_rotating else None
            if assignment:
                s.assigned_coffee = assignment.primary
                s.alternate_coffee = assignment.alternate
                s.assignment_reason = assignment.reason or ""

        named = sum(1 for s in stickers if s.is_rotating and s.assigned_coffee)
        print(f"  [OK] Named a coffee for {named}/{len(rotating)} rotating sticker(s)")
        for request in requests:
            a = results.get(request.key)
            if a:
                alt = f" (or: {a.alternate})" if a.alternate else " (no alternate available)"
                print(f"      {request.order_name} {request.customer_name}: {a.primary}{alt}  [{a.reason}]")

    def _calculate_sticker_numbers(self, stickers: List[StickerData]):
        """
        Calculate sticker numbers for each address.
        Groups stickers by address and assigns 1/N, 2/N, etc.

        Args:
            stickers: List of StickerData objects to update in place
        """
        # Group stickers by address key (name + address)
        address_groups: Dict[str, List[StickerData]] = {}

        for sticker in stickers:
            # Create a key based on customer name and address
            key = f"{sticker.customer_name}|{sticker.address_line1}|{sticker.city}"
            if key not in address_groups:
                address_groups[key] = []
            address_groups[key].append(sticker)

        # Assign sticker numbers within each group
        for key, group in address_groups.items():
            total = len(group)
            for i, sticker in enumerate(group, 1):
                sticker.sticker_number = i
                sticker.total_for_address = total

    def _process_single_order(self, order: Dict[str, Any]) -> List[StickerData]:
        """
        Process a single order and create stickers for each line item.

        Args:
            order: Order dictionary from Shopify

        Returns:
            List of StickerData objects for this order
        """
        stickers = []

        # Extract order-level info
        order_name = order.get('name', 'Unknown')

        # Customer info
        customer = order.get('customer', {})
        customer_name = f"{customer.get('first_name', '')} {customer.get('last_name', '')}".strip()
        if not customer_name:
            customer_name = "Unknown Customer"

        # Shipping address
        shipping = order.get('shipping_address', {})
        is_pickup = False

        if not shipping:
            # No shipping address = Pickup in Store order
            is_pickup = True
            address_line1 = "PICKUP IN STORE"
            address_line2 = ""
            city = STORE_CITY
            state = ""
            zip_code = ""
            requires_shipping = False
            print(f"  [INFO] Order {order_name} is pickup in store")
        else:
            address_line1 = shipping.get('address1', '')
            address_line2 = shipping.get('address2', '')
            city = shipping.get('city', '')
            state = shipping.get('province_code', shipping.get('province', ''))
            zip_code = shipping.get('zip', '')
            # Determine if requires shipping label
            requires_shipping = not self.is_local_delivery(city)

        # Process each line item
        line_items = order.get('line_items', [])

        if not line_items:
            print(f"  [WARNING] Order {order_name} has no line items, skipping")
            return stickers

        customer_id = str(customer.get('id') or '')
        order_id = str(order.get('id') or order_name)

        for item in line_items:
            quantity = item.get('quantity', 1)
            product_name = item.get('name', 'Unknown Product')

            # Extract variant information from variant_title
            variant_title = item.get('variant_title', '')

            # Also check properties (subscription orders often have grind info here)
            properties = item.get('properties', [])
            property_parts = []
            for prop in properties:
                prop_name = prop.get('name', '')
                prop_value = prop.get('value', '')
                # Skip internal/hidden properties (often start with _)
                if prop_value and not prop_name.startswith('_'):
                    property_parts.append(prop_value)

            # Combine variant_title and properties for complete info
            variant_parts = []
            if variant_title and variant_title != 'Default Title':
                variant_parts.append(variant_title)
            if property_parts:
                variant_parts.extend(property_parts)

            variant_info = ' / '.join(variant_parts) if variant_parts else ''

            # Is this a "rotating / Roaster's Choice" item that needs a real
            # coffee named on it? Returns the pool, or None for a named coffee.
            pool = classify_line_item(product_name, variant_title, self.config)

            grind = extract_grind(variant_info, product_name)
            size = extract_size(
                variant_info, product_name,
                default=self.config.get('default_size', '12 oz'),
            )

            # Stable per-line-item key. Every unit of this line item shares it,
            # so all its bags get the same coffee and a reprint is identical.
            line_key = f"{order_id}:{item.get('id') or product_name}"

            # Create one sticker per unit (quantity 2 = 2 stickers)
            for _ in range(quantity):
                sticker = StickerData(
                    order_name=order_name,
                    customer_name=customer_name,
                    address_line1=address_line1,
                    address_line2=address_line2,
                    city=city,
                    state=state,
                    zip_code=zip_code,
                    quantity=1,  # Each sticker represents 1 unit
                    product_name=product_name,
                    variant_info=variant_info,
                    requires_shipping=requires_shipping,
                    is_pickup=is_pickup,
                    is_rotating=pool is not None,
                    rotation_pool=pool or "",
                    grind=grind,
                    size=size,
                    line_key=line_key,
                    customer_id=customer_id,
                )

                stickers.append(sticker)

        return stickers

    def display_sticker_summary(self, stickers: List[StickerData]):
        """
        Display summary of sticker data (for testing/debugging).

        Args:
            stickers: List of StickerData objects
        """
        print(f"\n{'='*60}")
        print(f"STICKER DATA SUMMARY ({len(stickers)} stickers)")
        print(f"{'='*60}")

        local_count = sum(1 for s in stickers if not s.requires_shipping)
        shipping_count = sum(1 for s in stickers if s.requires_shipping)

        print(f"\nLocal Delivery: {local_count}")
        print(f"Requires Shipping: {shipping_count}")

        for i, sticker in enumerate(stickers, 1):
            ship_label = "**SHIP**" if sticker.requires_shipping else "LOCAL"

            print(f"\n{i}. [{ship_label}] Order {sticker.order_name}")
            print(f"   {sticker.customer_name}")
            print(f"   {sticker.address_line1}")
            if sticker.address_line2:
                print(f"   {sticker.address_line2}")
            print(f"   {sticker.city}, {sticker.state} {sticker.zip_code}")
            print(f"   {sticker.quantity}x {sticker.product_name}")
            if sticker.variant_info:
                print(f"      {sticker.variant_info}")

