"""The landing zone: every raw file is kept, then read into plain text cells.

People send sales data as spreadsheets, exports, notes and photos of printed tables. The
original is stored untouched. Reading it only produces text, and all judgement about what
the text means happens later, where it can be tested.
"""

import csv
import hashlib
import io
import json
import re
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

MAX_BYTES = 20 * 1024 * 1024
MAX_ROWS = 500_000
SURE = 60  # tesseract confidence, 0 to 100
UNREADABLE = "unreadable"


class UnreadableFile(ValueError):
    """The file cannot be turned into a table. The message is shown to the user."""


@dataclass(frozen=True, slots=True)
class RawFile:
    name: str
    path: Path


class LandingZone:
    def __init__(self, folder: Path):
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)

    def add(self, name: str, content: bytes) -> bool:
        """Store a file. Returns False if the same content is already here.

        The name on disk starts with a hash of the content. Sending one file twice, even
        under a new name, therefore cannot count its sales twice.
        """
        if not content or len(content) > MAX_BYTES:
            raise UnreadableFile(f"files must be between 1 byte and {MAX_BYTES // 2**20} MB")
        digest = hashlib.sha256(content).hexdigest()[:16]
        if any(self.folder.glob(f"{digest}__*")):
            return False
        # Keep letters, digits, dots and dashes only, so a name can never leave the folder.
        safe = re.sub(r"[^\w.-]+", "_", Path(name).name)[-80:]
        (self.folder / f"{digest}__{safe}").write_bytes(content)
        return True

    def files(self) -> list[RawFile]:
        return [RawFile(p.name.split("__", 1)[1], p) for p in sorted(self.folder.glob("*__*"))]


def read_table(name: str, content: bytes) -> pd.DataFrame:
    """Turn a file into a table where every cell is text."""
    kind = Path(name).suffix.lower()
    reader = READERS.get(kind)
    if reader is None:
        raise UnreadableFile(f"{name}: use one of {', '.join(sorted(READERS))}")
    try:
        table = reader(content)
    except UnreadableFile:
        raise
    except Exception as error:  # each library fails in its own way on a damaged file
        raise UnreadableFile(f"{name}: could not be read ({type(error).__name__})") from error
    table = table.fillna("").astype(str).apply(lambda c: c.str.strip())
    table.columns = [str(c).strip() for c in table.columns]
    table = table[(table != "").any(axis=1)].reset_index(drop=True)
    if table.empty or len(table.columns) < 2:
        raise UnreadableFile(f"{name}: no table with at least two columns was found")
    if len(table) > MAX_ROWS:
        raise UnreadableFile(f"{name}: more than {MAX_ROWS:,} rows")
    return table


def _text(content: bytes) -> pd.DataFrame:
    text = content.decode("utf-8-sig", errors="replace")
    try:
        separator = csv.Sniffer().sniff(text[:5000], ",;\t|").delimiter
        return pd.read_csv(io.StringIO(text), sep=separator, dtype=str, keep_default_na=False)
    except (csv.Error, pd.errors.ParserError):
        # Plain notes often line columns up with spaces.
        lines = [re.split(r"\s{2,}", line.strip()) for line in text.splitlines() if line.strip()]
        return _from_rows(lines)


def _json(content: bytes) -> pd.DataFrame:
    text = content.decode("utf-8-sig")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = [json.loads(line) for line in text.splitlines() if line.strip()]
    if isinstance(data, dict):  # {"orders": [...]}: use the first list inside
        data = next((v for v in data.values() if isinstance(v, list)), [data])
    return pd.json_normalize(data)


def _excel(content: bytes) -> pd.DataFrame:
    sheets = pd.read_excel(io.BytesIO(content), sheet_name=None, dtype=object)
    # One sheet per year is common. Sheets with different columns are something else.
    first = next(iter(sheets.values()))
    same = [s for s in sheets.values() if list(s.columns) == list(first.columns)]
    return pd.concat(same, ignore_index=True)


def _pdf(content: bytes) -> pd.DataFrame:
    import pdfplumber

    with pdfplumber.open(io.BytesIO(content)) as pdf:
        rows = [row for page in pdf.pages for table in page.extract_tables() for row in table]
    if not rows:
        raise UnreadableFile("no table found in this PDF. If it is a scan, send it as an image")
    header = rows[0]
    return _from_rows([header, *[r for r in rows[1:] if r != header]])


def _image(content: bytes) -> pd.DataFrame:
    """Read a photo or scan of a table.

    Words on one line are split into cells wherever the gap is wide. A number the reader
    was unsure about is marked unreadable, because a wrong figure is worse than a missing one.
    """
    import pytesseract
    from PIL import Image

    picture = Image.open(io.BytesIO(content)).convert("L")
    if picture.width < 1600:  # small text is the main cause of misreads
        scale = 1600 / picture.width
        picture = picture.resize((1600, round(picture.height * scale)))
    try:
        words = pytesseract.image_to_data(
            picture, config="--psm 6", output_type=pytesseract.Output.DATAFRAME
        )
    except pytesseract.TesseractNotFoundError as error:
        raise UnreadableFile("reading images needs the Tesseract program installed") from error
    words = words[words["conf"] >= 0]
    rows = []
    for _, line in words.groupby(["block_num", "par_num", "line_num"]):
        cells, right = [], None
        for word in line.sort_values("left").itertuples():
            text = str(word.text).strip()
            if not text or text == "nan":
                continue
            if word.conf < SURE and any(c.isdigit() for c in text):
                text = UNREADABLE
            if right is None or word.left - right > 1.2 * word.height:
                cells.append(text)
            else:
                cells[-1] += f" {text}"
            right = word.left + word.width
        rows.append(cells)
    return _from_rows(rows)


def _from_rows(rows: list[list]) -> pd.DataFrame:
    rows = [r for r in rows if len(r) > 1]
    if len(rows) < 2:
        raise UnreadableFile("no table found")
    header, width = rows[0], len(rows[0])
    return pd.DataFrame([(r + [""] * width)[:width] for r in rows[1:]], columns=header)


READERS = {
    ".csv": _text, ".tsv": _text, ".txt": _text, ".json": _json, ".jsonl": _json,
    ".xlsx": _excel, ".pdf": _pdf, ".png": _image, ".jpg": _image, ".jpeg": _image,
}  # fmt: skip
