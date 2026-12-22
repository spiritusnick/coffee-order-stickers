# Coffee order stickers

Turns a morning's unfulfilled Shopify orders into a sheet of Avery 5160 bag stickers that a packing team can follow without asking questions.

I built this for my small coffee company. This is a cleaned public copy: the people, addresses, coffees and barcodes in it are made up.

![Sample stickers](docs/stickers.png)

## The problem

"Roaster's choice" subscriptions arrive as "Rotating All Coffees". Nobody at the packing bench can fill that. We kept a paper chart on the wall, and people still got the same coffee twice in a row.

## What it does

- Names a real coffee, and one backup, on every rotating subscription.
- Never gives a customer the coffee or the backup from their last bag while there is enough in stock. If a pool is too small to avoid it, it relaxes the rule one step at a time and says so.
- Gives the same answer every time, so a reprint always matches the label already on the bag.
- Keeps orders that were bagged yesterday, but not delivered yet, off today's sheet.
- Skips cancelled and voided orders.
- Flags orders that ship, that are pickups and that are micro lots, and counts bags (1/3, 2/3, 3/3).
- Draws barcode sheets at Avery's published measurements, starting at any label on a half used sheet.

## Try it

No Shopify account needed.

```bash
pip install -r requirements.txt
python src/main.py --demo
python src/label_sheets.py upc --name "House Drip Whole Bean 12oz" --count 12 --start 4
pytest
```

PDFs land in `output/`. Print at 100% scale.

For live orders, copy `.env.example` to `.env`, add your store address and an Admin API token that can read orders and products, then run `python src/main.py`.

## How it fits together

| File | Job |
| --- | --- |
| `src/coffee_assignment.py` | Picks the coffee. No network and no clock, so it is easy to test |
| `src/coffee_catalog.py` | Decides what is in stock and which order lines need a pick |
| `src/order_processor.py` | One sticker per bag, with routing and counts |
| `src/pdf_generator.py` | Draws the sticker sheet |
| `src/packed_ledger.py` | Remembers what was already bagged |
| `src/label_sheets.py` | Barcode sheets and a printer calibration page |
| `config/` | The rotation, short names and barcodes |

Customer history lives in `data/`, which git ignores.

Built with Claude Code.
