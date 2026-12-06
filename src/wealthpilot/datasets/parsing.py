"""Turn an uploaded CSV or JSON file into rows of strings, reporting every problem.

Both formats are normalised to the same shape (a list of ``Row``: line or record number plus a
dict of column -> text), so one set of validators serves CSV and JSON alike. Parsing never
executes anything from the file: only ``csv`` and ``json`` from the standard library are used.
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass, field

from .schema import CASH_SYMBOL, LIMIT_COLUMNS, LIST_SEPARATOR, MAX_ROWS, MAX_UPLOAD_BYTES, SCHEMAS


@dataclass(frozen=True)
class Issue:
    severity: str  # "error" (blocks the run), "warning" (run allowed, read it), "notice" (information)
    file: str  # clients | holdings | market | instruments | dataset
    message: str
    row: int | None = None  # CSV line number (header = 1) or JSON record number (first = 1)
    column: str | None = None

    def as_dict(self) -> dict:
        return {"severity": self.severity, "file": self.file, "row": self.row, "column": self.column,
                "message": self.message}


@dataclass(frozen=True)
class Row:
    number: int
    values: dict[str, str]


@dataclass
class ParsedTable:
    kind: str
    filename: str
    rows: list[Row] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(i.severity == "error" for i in self.issues)


def parse_upload(kind: str, filename: str, data: bytes) -> ParsedTable:
    """Parse one uploaded file of the given kind (clients, holdings, market, instruments)."""
    if kind not in SCHEMAS:
        raise ValueError(f"unknown dataset kind {kind!r}")
    table = ParsedTable(kind, filename)
    err = lambda msg, **kw: table.issues.append(Issue("error", kind, msg, **kw))  # noqa: E731
    name = (filename or "").lower()
    if not name.endswith((".csv", ".json")):
        err(f"{filename!r}: unsupported file type; upload a .csv or .json file")
        return table
    if len(data) > MAX_UPLOAD_BYTES:
        err(f"{filename!r} is {len(data):,} bytes; the limit is {MAX_UPLOAD_BYTES:,}")
        return table
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        err(f"{filename!r} is not UTF-8 text ({exc.reason} at byte {exc.start})")
        return table
    if not text.strip():
        err(f"{filename!r} is empty")
        return table
    if name.endswith(".csv"):
        _parse_csv(table, text)
    else:
        _parse_json(table, text)
    if table.ok:
        _check_columns(table)
    return table


# ----------------------------------------------------------------------------- CSV

def _parse_csv(table: ParsedTable, text: str) -> None:
    kind = table.kind
    try:
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        header = next(reader, None)
        if not header or not any(h.strip() for h in header):
            table.issues.append(Issue("error", kind, "the CSV has no header row", row=1))
            return
        cols = [h.strip().lower() for h in header]
        dup = sorted({c for c in cols if cols.count(c) > 1})
        if dup:
            table.issues.append(Issue("error", kind, f"duplicate column(s) in header: {', '.join(dup)}", row=1))
            return
        if "" in cols:
            table.issues.append(Issue("error", kind, "the header has an empty column name", row=1))
            return
        table.columns = cols
        for raw in reader:
            line = reader.line_num
            if not raw or not any(c.strip() for c in raw):
                continue  # blank line
            if len(table.rows) >= MAX_ROWS:
                table.issues.append(Issue("error", kind, f"more than {MAX_ROWS:,} data rows", row=line))
                return
            if len(raw) != len(cols):
                table.issues.append(Issue("error", kind, f"expected {len(cols)} fields, found {len(raw)}", row=line))
                continue
            table.rows.append(Row(line, {c: v.strip() for c, v in zip(cols, raw)}))
    except csv.Error as exc:
        table.issues.append(Issue("error", kind, f"malformed CSV: {exc}"))


# ---------------------------------------------------------------------------- JSON

def _scalar(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float, str)):
        return str(value).strip() if not isinstance(value, float) else repr(value)
    raise TypeError(f"expected a single value, found {type(value).__name__}")


def _parse_json(table: ParsedTable, text: str) -> None:
    kind = table.kind
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as exc:
        table.issues.append(Issue("error", kind, f"invalid JSON: {exc.msg} (line {exc.lineno}, column {exc.colno})"))
        return
    container_key = {"clients": "clients", "holdings": "portfolios", "market": "prices", "instruments": "instruments"}[kind]
    records = doc.get(container_key) if isinstance(doc, dict) else doc
    if not isinstance(records, list):
        table.issues.append(Issue("error", kind, f"expected a JSON list, or an object with a {container_key!r} list"))
        return
    columns: list[str] = []
    for n, rec in enumerate(records, start=1):
        if len(table.rows) >= MAX_ROWS:
            table.issues.append(Issue("error", kind, f"more than {MAX_ROWS:,} records", row=n))
            return
        if not isinstance(rec, dict):
            table.issues.append(Issue("error", kind, "each record must be a JSON object", row=n))
            continue
        try:
            flat = _flatten(kind, rec)
        except (TypeError, ValueError) as exc:
            table.issues.append(Issue("error", kind, str(exc), row=n))
            continue
        for values in flat:
            for c in values:
                if c not in columns:
                    columns.append(c)
            table.rows.append(Row(n, values))
    table.columns = columns


def _flatten(kind: str, rec: dict) -> list[dict[str, str]]:
    rec = {str(k).strip().lower(): v for k, v in rec.items()}
    if kind == "clients":
        out: dict[str, str] = {}
        for k, v in rec.items():
            if k == "asset_class_limits":
                if not isinstance(v, dict):
                    raise TypeError("asset_class_limits must be an object, e.g. {\"equity\": 0.6}")
                for ac, cap in v.items():
                    col = f"limit_{str(ac).strip().lower()}"
                    if col not in LIMIT_COLUMNS:
                        raise ValueError(f"unknown asset class {ac!r} in asset_class_limits")
                    out[col] = _scalar(cap)
            elif k in ("excluded_sectors", "excluded_symbols") and isinstance(v, list):
                out[k] = LIST_SEPARATOR.join(_scalar(x) for x in v)
            else:
                out[k] = _scalar(v)
        return [out]
    if kind == "holdings":  # {"client_id", "cash", "positions": [{"symbol", "quantity", ...}]}
        if "positions" not in rec and "cash" not in rec:
            return [{k: _scalar(v) for k, v in rec.items()}]  # already one row per holding
        cid = _scalar(rec.get("client_id"))
        extra = sorted(set(rec) - {"client_id", "cash", "positions"})
        if extra:
            raise ValueError(f"unknown portfolio field(s): {', '.join(extra)}")
        rows = []
        if "cash" in rec:
            rows.append({"client_id": cid, "symbol": CASH_SYMBOL, "quantity": _scalar(rec["cash"])})
        positions = rec.get("positions", [])
        if isinstance(positions, dict):  # {"GOVS": 100}
            positions = [{"symbol": s, "quantity": q} for s, q in positions.items()]
        if not isinstance(positions, list):
            raise TypeError("positions must be a list of {symbol, quantity} objects")
        for p in positions:
            if not isinstance(p, dict):
                raise TypeError("each position must be an object with symbol and quantity")
            rows.append({"client_id": cid, **{str(k).strip().lower(): _scalar(v) for k, v in p.items()}})
        return rows
    return [{k: _scalar(v) for k, v in rec.items()}]


# -------------------------------------------------------------------------- columns

def _check_columns(table: ParsedTable) -> None:
    schema = SCHEMAS[table.kind]
    known = {c.name for c in schema}
    present = set(table.columns)
    missing = [c.name for c in schema if c.required and c.name not in present]
    if missing:
        table.issues.append(Issue("error", table.kind, "missing required column(s): " + ", ".join(missing)))
    if not table.rows and not missing:
        table.issues.append(Issue("error", table.kind, "the file contains no data rows"))
    unknown = [c for c in table.columns if c not in known]
    if unknown:
        table.issues.append(Issue("error", table.kind, "unrecognised column(s): " + ", ".join(unknown)
                                  + " (check the spelling against the template)"))
    for c in schema:
        if c.name in present and not c.used_by_engine:
            table.issues.append(Issue("notice", table.kind, f"column '{c.name}' is accepted for reference but is "
                                      "NOT used by the WealthPilot engine", column=c.name))
