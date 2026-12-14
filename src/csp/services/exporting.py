"""Report export to CSV and Excel (guide Phase 10; PRD 13).

An export holds exactly the rows and columns the person saw on the page: the same scope, the same hidden
commercial columns, the same row ceiling. Every export is audited (report, format, row count, filters).

Spreadsheet programs treat a cell that starts with `=`, `+`, `-`, `@`, tab or carriage return as a formula
(CSV injection). Text cells that start with one of those characters are written with a leading apostrophe,
in CSV and in Excel alike; numbers are written as numbers.
"""
from __future__ import annotations

import csv
import io
from datetime import date

from openpyxl import Workbook
from openpyxl.styles import Font

from . import reports

FORMATS = {"csv": ("text/csv; charset=utf-8", "csv"),
           "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx")}
_DANGER = ("=", "+", "-", "@", "\t", "\r")
NUMERIC = ("int", "num", "money", "pct", "signed")


def safe_text(value) -> str:
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(_DANGER) else text


def cell(value, kind: str):
    """The value written to a file: numbers stay numbers (percentages as fractions), text is made safe."""
    if value is None:
        return None
    if kind in NUMERIC and isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    return safe_text(value)


def _matrix(result: dict) -> tuple[list[str], list[list]]:
    cols = result["columns"]
    header = [safe_text(c["label"]) for c in cols]
    body = [[cell(r.get(c["key"]), c["kind"]) for c in cols] for r in result["rows"]]
    if result.get("total"):
        body.append([cell(result["total"].get(c["key"]), c["kind"]) for c in cols])
    return header, body


def to_csv(result: dict) -> bytes:
    header, body = _matrix(result)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(header)
    w.writerows(body)
    return ("﻿" + buf.getvalue()).encode("utf-8")  # the BOM makes Excel read UTF-8


def to_xlsx(result: dict, filters: dict) -> bytes:
    header, body = _matrix(result)
    wb = Workbook()
    ws = wb.active
    ws.title = result["title"][:31]
    ws.append(header)
    for c in ws[1]:
        c.font = Font(bold=True)
    kinds = [c["kind"] for c in result["columns"]]
    for row in body:
        ws.append(row)
        for i, k in enumerate(kinds):
            c = ws.cell(row=ws.max_row, column=i + 1)
            if c.data_type == "f":  # never a formula, whatever the text
                c.data_type = "s"
            if k == "money":
                c.number_format = "#,##0.00"
            elif k == "pct":
                c.number_format = "0.0%"
    about = wb.create_sheet("About")
    about.append(["Report", safe_text(result["title"])])
    about.append(["Exported", date.today().isoformat()])
    for k, v in reports.to_params(filters).items():
        about.append([safe_text(k), safe_text(v)])
    for n in result.get("notes") or []:
        about.append(["Note", safe_text(n)])
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def filename(result: dict, fmt: str) -> str:
    return f"csp-{result['key'].replace('_', '-')}-{date.today().isoformat()}.{FORMATS[fmt][1]}"
