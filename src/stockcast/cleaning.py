"""Work out what each column means, then bring every file to one shape."""

import re
from dataclasses import asdict, dataclass

import pandas as pd

NAMES = {
    "date": ("date", "month", "day", "period", "time", "dt"),
    "amount": ("amount", "sales", "qty", "quantity", "units", "total", "value", "revenue",
               "turnover", "sold", "scripts", "count"),
    "region": ("region", "state", "city", "store", "branch", "location", "area", "outlet",
               "borough", "concession"),
    "category": ("category", "product", "item", "sku", "industry", "type", "medicine", "brand"),
}  # fmt: skip
SAMPLE = 300


@dataclass(frozen=True, slots=True)
class Columns:
    """Which column of a file means what."""

    date: str
    amount: str
    region: str
    category: str | None = None

    def as_dict(self) -> dict:
        return asdict(self)


def to_number(text: pd.Series) -> pd.Series:
    """Read "₹1,25,000.50", "$1,250" and "(300)" the way the person who typed them would."""
    text = text.str.strip().str.replace(r"^\((.*)\)$", r"-\1", regex=True)
    currency = r"^(-?)\s*(?:rs\.?|inr|usd|aud|[₹$€£])\s*"
    text = text.str.replace(currency, r"\1", regex=True, case=False)
    return pd.to_numeric(text.str.replace(",", "").str.strip(), errors="coerce")


def day_comes_first(text: pd.Series) -> bool:
    """Decide between 03/04 as 3 April and as 4 March, using the whole column.

    One value like 25/04 settles it for every row. If nothing does, day first is used, as in
    India, Britain and Australia.
    """
    parts = text.str.extract(r"^\s*(\d{1,2})[/.-](\d{1,2})[/.-]\d{2,4}").astype(float)
    return not (parts[1].gt(12).any() and not parts[0].gt(12).any())


def to_date(text: pd.Series) -> pd.Series:
    first = day_comes_first(text)
    # A year at the front is never ambiguous, so it must not be affected by the setting.
    iso = text.str.match(r"^\s*\d{4}")
    parts = [
        pd.to_datetime(text[rows], errors="coerce", format="mixed", dayfirst=setting, utc=True)
        for rows, setting in ((iso, False), (~iso, first))
    ]
    dates = pd.concat(parts).reindex(text.index).dt.tz_localize(None)
    # A quantity such as 1016 also reads as a year. Sales records do not go back that far.
    return dates.where(dates.dt.year.between(1950, 2100))


def guess_columns(table: pd.DataFrame) -> Columns:
    """Use the header first, then the contents. Raise if the file does not look like sales."""
    head = table.head(SAMPLE)
    dates = {c: to_date(head[c]).notna().mean() for c in table}
    numbers = {c: to_number(head[c]).notna().mean() for c in table}

    def named(column: str, role: str) -> int:
        words = re.findall(r"[a-z]+", column.lower())
        return sum(word in NAMES[role] for word in words)

    free = list(table.columns)

    def take(role: str, fits: dict) -> str | None:
        # A clear header earns a messy column more trust than an unknown one gets.
        options = [c for c in free if fits[c] > (0.3 if named(c, role) else 0.5)]
        if not options:
            return None
        best = max(options, key=lambda c: (named(c, role), fits[c], -free.index(c)))
        free.remove(best)
        return best

    # A plain number such as 7 can be read as a date, so numbers do not count as dates.
    date = take("date", {c: dates[c] * (numbers[c] < 0.5 or named(c, "date") > 0) for c in table})
    amount = take("amount", numbers)
    words = {c: float(numbers[c] < 0.5 or named(c, "region") > 0) for c in table}
    # With a clear product column but no clear place, the product is still a category.
    region = take("region", words)
    category = take("category", words)
    if region and category and named(region, "category") > named(region, "region"):
        region, category = category, region
    if not (date and amount and region):
        lacking = [n for n, c in (("date", date), ("amount", amount), ("group", region)) if not c]
        raise ValueError(f"could not find a column for: {', '.join(lacking)}")
    return Columns(date, amount, region, category)


def standardise(table: pd.DataFrame, columns: Columns, source: str) -> pd.DataFrame:
    """One row per input row, in the shape every file shares."""
    missing = {c for c in columns.as_dict().values() if c} - set(table.columns)
    if missing:
        raise ValueError(f"{source}: no column called {', '.join(sorted(missing))}")
    return pd.DataFrame(
        {
            "region": table[columns.region],
            "category": table[columns.category] if columns.category else "All",
            "when": to_date(table[columns.date]),
            "value": to_number(table[columns.amount]),
            "raw_date": table[columns.date],
            "raw_amount": table[columns.amount],
            "origin": [f"{source}, row {i}" for i in range(1, len(table) + 1)],
        }
    )


def one_spelling(names: pd.Series) -> pd.Series:
    """Treat "Pune", "PUNE" and " pune" as one place, under its most common spelling."""
    names = names.str.replace(r"\s+", " ", regex=True).str.strip()
    key = names.str.casefold()
    return key.map(names.groupby(key).agg(lambda g: g.mode().iloc[0]))


def monthly(rows: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Add rows up to months. Returns the totals, and the rows that could not be used."""
    rows = rows.assign(region=one_spelling(rows["region"]), category=one_spelling(rows["category"]))
    good = rows["when"].notna() & rows["value"].ge(0) & rows["region"].ne("")
    kept = rows[good].assign(month=lambda d: d["when"].dt.to_period("M"))
    if len(kept):
        # A month of single orders that stops early would look like a crash in demand, so it is
        # held back. Rows all dated the 1st are monthly totals and are already complete.
        last = kept["when"].max()
        newest = kept.loc[kept["month"] == last.to_period("M"), "when"]
        if newest.dt.day.ne(1).any() and (last + pd.Timedelta(days=3)).month == last.month:
            kept = kept[kept["month"] < last.to_period("M")]
    totals = kept.groupby(["region", "category", "month"], as_index=False)["value"].sum()
    totals["month"] = totals["month"].astype(str) + "-01"
    return totals, rows[~good]
