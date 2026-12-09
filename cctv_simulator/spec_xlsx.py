"""Specification workbook (.xlsx) -> text (Tk-free).

One ``## <sheet title>`` heading per sheet, then one line per non-empty row with
the non-empty cells joined by " | ". ``split_spec_profiles`` cuts on those headings.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Tuple


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip().replace("\r", " ").replace("\n", " ")


def read_workbook(path: Any) -> Tuple[str, List[Dict[str, Any]]]:
    """(text, sheets) of a workbook; ``sheets`` = [{"title", "rows"}] (rows = non-empty lines)."""
    from openpyxl import load_workbook

    wb = load_workbook(Path(path), read_only=True, data_only=True)
    try:
        out: List[str] = []
        sheets: List[Dict[str, Any]] = []
        for ws in wb.worksheets:
            out.append(f"## {ws.title}")
            rows = 0
            for row in ws.iter_rows(values_only=True):
                cells = [c for c in (_cell(v) for v in row) if c]
                if cells:
                    out.append(" | ".join(cells))
                    rows += 1
            sheets.append({"title": ws.title, "rows": rows})
    finally:
        wb.close()
    return "\n".join(out), sheets
