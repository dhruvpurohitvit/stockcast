"""Create the messy sample: one made-up distributor, five file formats, one known answer.

The numbers are invented. The mess is typical: other column names, other date styles, mixed
spelling, currency signs, single orders in one file and monthly totals in the next.
"""

import json
from pathlib import Path

import numpy as np
import pandas as pd
from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parents[1] / "data" / "messy"
CITIES = {"Pune": 1.0, "Mumbai": 1.9, "Nagpur": 0.6, "Nashik": 0.5}
ITEMS = {"Rice": (420, 0.06), "Cooking oil": (310, 0.14), "Snacks": (180, 0.32)}
rng = np.random.default_rng(11)

rows = []
for city, size in CITIES.items():
    for item, (base, swing) in ITEMS.items():
        level = base * size
        for i, month in enumerate(pd.period_range("2019-01", "2025-12", freq="M")):
            festival = {10: 1.0, 11: 0.8, 3: 0.3}.get(month.month, 0)
            value = level * 1.007**i * (1 + swing * festival) * np.exp(rng.normal(0, 0.035))
            rows.append((city, item, month, round(value)))
truth = pd.DataFrame(rows, columns=["region", "category", "month", "amount"])


def between(first: str, last: str) -> pd.DataFrame:
    return truth[truth["month"].between(pd.Period(first), pd.Period(last))]


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)

    # 1. A CSV of single orders, with Indian dates, rupee signs and careless spelling.
    orders = []
    for r in between("2019-01", "2021-12").itertuples():
        cuts = np.sort(rng.integers(1, r.amount, 2))
        for part in np.diff([0, *cuts, r.amount]):
            day = rng.integers(1, r.month.days_in_month + 1)
            city = rng.choice([r.region, r.region.upper(), f" {r.region} ", r.region.lower()],
                              p=[0.7, 0.1, 0.1, 0.1])  # fmt: skip
            orders.append((f"{day:02d}/{r.month:%m/%Y}", city, r.category, f"₹{part:,}"))
    orders = pd.DataFrame(orders, columns=["Order Date", "City", "Product", "Sales"])
    broken = pd.DataFrame(
        [("31/02/2020", "Pune", "Rice", "₹40"), ("12/05/2020", "Mumbai", "Snacks", "n/a"),
         ("14/08/2021", "Nagpur", "Rice", "₹-25"), ("02/09/2021", "", "Rice", "₹60")],
        columns=orders.columns)  # fmt: skip
    orders = pd.concat([orders, broken]).sample(frac=1, random_state=3)
    orders.to_csv(OUT / "orders_2019_2021.csv", index=False, encoding="utf-8-sig")

    # 2. A workbook with one sheet per year and real date cells.
    with pd.ExcelWriter(OUT / "branch sales 2022-23.xlsx") as book:
        for year in (2022, 2023):
            part = between(f"{year}-01", f"{year}-12")
            pd.DataFrame(
                {"Branch": part["region"], "Item": part["category"],
                 "Month": part["month"].dt.to_timestamp(), "Qty Sold": part["amount"]}
            ).to_excel(book, sheet_name=str(year), index=False)  # fmt: skip

    # 3. An export from another system.
    part = between("2024-01", "2024-12")
    export = [{"period": str(r.month), "store": r.region.upper(), "sku": r.category,
               "units": int(r.amount)} for r in part.itertuples()]  # fmt: skip
    (OUT / "export_2024.json").write_text(json.dumps({"rows": export}, indent=1))

    # 4. Notes typed in a text file, lined up with spaces.
    lines = [f"{'Month':<14}{'Location':<14}{'Product':<16}Total"]
    lines += [f"{r.month:%b %Y}".ljust(14) + r.region.ljust(14) + r.category.ljust(16)
              + f"{r.amount:,}" for r in between("2025-01", "2025-06").itertuples()]  # fmt: skip
    (OUT / "notes_2025_h1.txt").write_text("\n".join(lines) + "\n")

    # 5. A scan of a printed table: slightly tilted, grey and noisy.
    part = between("2025-07", "2025-12")
    font = ImageFont.load_default(26)
    page = Image.new("L", (1240, 130 + 38 * len(part)), 246)
    draw = ImageDraw.Draw(page)
    left = (70, 340, 620, 950)
    for x, text in zip(left, ("Date", "City", "Product", "Quantity"), strict=True):
        draw.text((x, 40), text, 25, font)
    for i, r in enumerate(part.itertuples()):
        cells = (f"01-{r.month:%m-%Y}", r.region, r.category, str(r.amount))
        for x, text in zip(left, cells, strict=True):
            draw.text((x, 90 + 38 * i), text, 45, font)
    page = page.rotate(0.15, fillcolor=246, resample=Image.Resampling.BICUBIC)
    noisy = np.asarray(page, dtype=float) + rng.normal(0, 7, (page.height, page.width))
    Image.fromarray(noisy.clip(0, 255).astype("uint8")).save(OUT / "scan_2025_h2.png")

    answer = truth.assign(month=truth["month"].astype(str) + "-01")
    answer.to_csv(OUT.parent / "messy_answer.csv", index=False)


if __name__ == "__main__":
    main()
