"""troy_excel.py — lets Troy EDIT an Excel workbook Paul sends him and hand back
the next revision, the way Claude does.

How it works
  * When Paul attaches an .xlsx, app.py calls open_workbook(); Troy keeps a
    working copy in memory. Paul's original file is never touched.
  * Troy's brain gets the TOOLS below: read cells (values AND formulas), find
    text, write cells, copy a formula down, shift rows (Paul's no-delete
    rule), count filled cells, undo, and save the next revision.
  * excel_save makes the new file; app.py shows a download button under
    Troy's reply.

Nothing here talks to the internet or GitHub. Workbooks live only in the
browser session and are gone when the session ends. (*.xlsx is blocked in
.gitignore so a tracker can never be committed by accident.)
"""

import io
import re
from copy import copy
from datetime import datetime

try:
    import openpyxl
    from openpyxl.formula.translate import Translator
    from openpyxl.utils import column_index_from_string, get_column_letter, range_boundaries
except ImportError:          # app.py already tells Paul if openpyxl is missing
    openpyxl = None

try:
    import streamlit as st
    _STATE = st.session_state
except Exception:            # running the self-test outside Streamlit
    _STATE = {}

MAX_READ_CELLS = 4000        # cells returned by one excel_read
MAX_UNDO = 8                 # snapshots kept for excel_undo
_DATE_RE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")
_ISO_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")


# ---------------------------------------------------------------- state
def _book():
    return _STATE.get("excel_book") if hasattr(_STATE, "get") else None


def is_open():
    return _book() is not None


def open_workbook(name, data):
    """Keep a working copy of an Excel file Paul just attached. Returns a problem or None."""
    if openpyxl is None:
        return "openpyxl isn't installed"
    vba = name.lower().endswith(".xlsm")
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=False, keep_vba=vba)
        vals = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    except Exception:
        return f"Troy couldn't open {name} for editing."
    _STATE["excel_book"] = {"name": name, "orig": data, "wb": wb, "vals": vals,
                            "vba": vba, "log": [], "undo": [], "saved": None}
    return None


def take_saved():
    """The file excel_save made during this turn (name, bytes), then forget it."""
    b = _book()
    if not b or not b.get("saved"):
        return None
    out, b["saved"] = b["saved"], None
    return out


# ---------------------------------------------------------------- helpers
def _ws(sheet):
    wb = _book()["wb"]
    if sheet in wb.sheetnames:
        return wb[sheet]
    for n in wb.sheetnames:                       # forgive case / stray spaces
        if n.strip().lower() == str(sheet).strip().lower():
            return wb[n]
    raise ValueError(f"No tab named '{sheet}'. Tabs are: " + ", ".join(wb.sheetnames))


def _show(v):
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.strftime("%m/%d/%Y")
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _convert(value):
    """Text from the brain -> what goes in the cell (formula, date, number, text, blank)."""
    if value is None:
        return None, None
    if not isinstance(value, str):
        return value, None
    s = value.strip()
    if s == "":
        return None, None
    if s.startswith("="):
        return s, None
    if s.lower().startswith("text:"):             # force text, e.g. "text:0042"
        return value[5:], None
    m = _DATE_RE.match(s)
    if m:
        mo, d, y = map(int, m.groups())
        return datetime(y, mo, d), "mm/dd/yyyy"   # raises ValueError on 7/00/2026
    m = _ISO_RE.match(s)
    if m:
        y, mo, d = map(int, m.groups())
        return datetime(y, mo, d), "mm/dd/yyyy"
    if re.fullmatch(r"-?\d+(\.\d+)?", s):
        return (float(s) if "." in s else int(s)), None
    if re.fullmatch(r"-?\d+(\.\d+)?%", s):
        return float(s[:-1]) / 100, "0%"
    return value, None


def _snapshot(what):
    b = _book()
    buf = io.BytesIO()
    b["wb"].save(buf)
    b["undo"].append((what, buf.getvalue(), len(b["log"])))
    del b["undo"][:-MAX_UNDO]


def _set(ws, ref, value, fmt=None):
    cell = ws[ref]
    if type(cell).__name__ == "MergedCell":
        raise ValueError(f"{ref} is inside a merged block — write to its top-left cell instead")
    old = cell.value
    cell.value = value
    if fmt and isinstance(value, datetime):
        cell.number_format = fmt
    elif fmt:
        cell.number_format = fmt
    if _show(old) != _show(value):
        _book()["log"].append(f"{ws.title}!{ref}: '{_show(old)}' → '{_show(value)}'")


def _move_value(ws, src, dst):
    """Move one cell's content (formula shifted to its new row) — styles stay put."""
    v = ws[src].value
    if isinstance(v, str) and v.startswith("="):
        v = Translator(v, origin=src).translate_formula(dst)
    ws[dst].value = v
    if isinstance(v, datetime):
        ws[dst].number_format = ws[src].number_format


# ---------------------------------------------------------------- tools
def t_info(_):
    b = _book()
    lines = [f"Open workbook: {b['name']} (edits so far: {len(b['log'])})"]
    for ws in b["wb"].worksheets:
        lines.append(f"- '{ws.title}': rows 1-{ws.max_row}, columns A-{get_column_letter(ws.max_column)}"
                     + (f", frozen at {ws.freeze_panes}" if ws.freeze_panes else "")
                     + (f", print area {ws.print_area}" if ws.print_area else ""))
    return "\n".join(lines)


def t_read(a):
    ws = _ws(a["sheet"])
    vals = _book()["vals"][ws.title] if ws.title in _book()["vals"].sheetnames else None
    c1, r1, c2, r2 = range_boundaries(a["range"].upper())
    c2, r2 = c2 or ws.max_column, r2 or ws.max_row
    if (c2 - c1 + 1) * (r2 - r1 + 1) > MAX_READ_CELLS:
        return f"That's more than {MAX_READ_CELLS} cells — read a smaller range."
    out = []
    for r in range(r1, r2 + 1):
        cells = []
        for c in range(c1, c2 + 1):
            ref = f"{get_column_letter(c)}{r}"
            v = ws[ref].value
            if v is None or str(v).strip() == "":
                continue
            if isinstance(v, str) and v.startswith("="):
                last = _show(vals[ref].value) if vals is not None else ""
                cells.append(f"{ref}={v}  [last saved value: {last or 'none'}]")
            else:
                cells.append(f"{ref}={_show(v)}")
        if cells:
            out.append(" | ".join(cells))
    return "\n".join(out) or "(all blank)"


def t_find(a):
    want = str(a["text"]).strip().lower()
    tabs = [_ws(a["sheet"])] if a.get("sheet") else _book()["wb"].worksheets
    hits = []
    for ws in tabs:
        for row in ws.iter_rows():
            for cell in row:
                if cell.value is not None and want in _show(cell.value).lower():
                    hits.append(f"{ws.title}!{cell.coordinate} = {_show(cell.value)}")
                    if len(hits) >= 200:
                        return "\n".join(hits) + "\n(first 200 matches)"
    return "\n".join(hits) or f"'{a['text']}' not found."


def t_write(a):
    ws = _ws(a["sheet"])
    edits = a.get("cells") or []
    if not edits:
        return "No cells given."
    prepared = []
    for e in edits:                                # check everything before changing anything
        try:
            v, fmt = _convert(e.get("value"))
        except ValueError:
            return f"'{e.get('value')}' for {e.get('cell')} isn't a real date. Nothing was changed."
        prepared.append((str(e["cell"]).upper(), v, fmt))
    _snapshot(f"write {len(prepared)} cell(s) on {ws.title}")
    for ref, v, fmt in prepared:
        _set(ws, ref, v, fmt)
    return f"Wrote {len(prepared)} cell(s) on '{ws.title}'."


def t_fill_formula(a):
    ws = _ws(a["sheet"])
    src = a["from_cell"].upper()
    f = ws[src].value
    if not (isinstance(f, str) and f.startswith("=")):
        return f"{src} has no formula to copy."
    c1, r1, c2, r2 = range_boundaries(a["to_range"].upper())
    _snapshot(f"fill {src} into {a['to_range']}")
    n = 0
    for r in range(r1, r2 + 1):
        for c in range(c1, c2 + 1):
            ref = f"{get_column_letter(c)}{r}"
            if ref == src:
                continue
            new = Translator(f, origin=src).translate_formula(ref)
            _set(ws, ref, new)
            if ws[src].number_format:
                ws[ref].number_format = ws[src].number_format
            n += 1
    return f"Copied the formula in {src} to {n} cell(s) on '{ws.title}', row references adjusted."


def _block(a):
    ws = _ws(a["sheet"])
    c1 = column_index_from_string(a.get("first_col", "A").upper())
    c2 = column_index_from_string(a["last_col"].upper())
    return ws, c1, c2, int(a["row"]), int(a["last_row"])


def t_remove_row(a):
    """Paul's rule: never delete rows — shift the values below up and blank the last one."""
    ws, c1, c2, row, last = _block(a)
    if not row < last + 1:
        return "row must be at or above last_row."
    gone = " | ".join(_show(ws.cell(row, c).value) for c in range(c1, c2 + 1) if ws.cell(row, c).value is not None)
    _snapshot(f"remove row {row} on {ws.title}")
    for r in range(row, last):
        for c in range(c1, c2 + 1):
            col = get_column_letter(c)
            _move_value(ws, f"{col}{r + 1}", f"{col}{r}")
    for c in range(c1, c2 + 1):
        ws.cell(last, c).value = None
    _book()["log"].append(f"{ws.title}: removed row {row} ({gone[:120]}) — rows {row + 1}-{last} shifted up")
    return f"Removed row {row} on '{ws.title}' by shifting rows {row + 1}-{last} up. Formulas were re-pointed. Renumber any # column now."


def t_open_row(a):
    """Make an empty row at `row` by shifting the values below down (last_row must be empty)."""
    ws, c1, c2, row, last = _block(a)
    if any(ws.cell(last, c).value not in (None, "") for c in range(c1, c2 + 1)):
        return f"Row {last} isn't empty, so there's no room to shift down. Nothing was changed."
    _snapshot(f"open row {row} on {ws.title}")
    for r in range(last, row, -1):
        for c in range(c1, c2 + 1):
            col = get_column_letter(c)
            _move_value(ws, f"{col}{r - 1}", f"{col}{r}")
    for c in range(c1, c2 + 1):
        ws.cell(row, c).value = None
    _book()["log"].append(f"{ws.title}: opened an empty row at {row} — rows {row}-{last - 1} shifted down")
    return f"Row {row} on '{ws.title}' is now empty; rows below moved down one. Formulas were re-pointed."


def t_copy_row(a):
    """Copy one row to another tab with a column map, e.g. Master → Completed."""
    src = _ws(a["from_sheet"])
    dst = _ws(a["to_sheet"])
    fr, tr = int(a["from_row"]), int(a["to_row"])
    cmap = {k.upper(): v.upper() for k, v in (a.get("column_map") or {}).items()}
    if not cmap:
        return "Give a column_map (source column → target column)."
    _snapshot(f"copy {src.title} row {fr} → {dst.title} row {tr}")
    for s, d in cmap.items():
        v = src[f"{s}{fr}"].value
        if isinstance(v, str) and v.startswith("="):
            v = _book()["vals"][src.title][f"{s}{fr}"].value   # bring the value, not the formula
        _set(dst, f"{d}{tr}", v, src[f"{s}{fr}"].number_format if isinstance(v, datetime) else None)
    return f"Copied {len(cmap)} field(s) from '{src.title}' row {fr} to '{dst.title}' row {tr}."


def t_count(a):
    ws = _ws(a["sheet"])
    col = a["column"].upper()
    r1, r2 = int(a["first_row"]), int(a["last_row"])
    filled = [r for r in range(r1, r2 + 1) if ws[f"{col}{r}"].value not in (None, "")]
    want = a.get("equals")
    if want is not None:
        filled = [r for r in filled if _show(ws[f"{col}{r}"].value).strip().lower() == str(want).strip().lower()]
    return f"{len(filled)} cell(s) in {ws.title}!{col}{r1}:{col}{r2}" + (f" equal '{want}'" if want else " are filled") + \
        (f" (rows {', '.join(map(str, filled[:60]))})" if filled else "")


def t_set_format(a):
    """Freeze panes / print area — they drift week to week."""
    ws = _ws(a["sheet"])
    _snapshot(f"layout on {ws.title}")
    done = []
    if a.get("freeze_panes"):
        ws.freeze_panes = a["freeze_panes"].upper()
        done.append(f"froze panes at {ws.freeze_panes}")
    if a.get("print_area"):
        ws.print_area = a["print_area"].upper()
        done.append(f"print area {a['print_area'].upper()}")
    _book()["log"].append(f"{ws.title}: " + ", ".join(done))
    return "Done: " + ", ".join(done) if done else "Nothing to change."


def t_undo(_):
    b = _book()
    if not b["undo"]:
        return "Nothing to undo."
    what, data, log_len = b["undo"].pop()
    b["wb"] = openpyxl.load_workbook(io.BytesIO(data), data_only=False, keep_vba=b["vba"])
    del b["log"][log_len:]
    return f"Undid: {what}."


def t_changes(_):
    log = _book()["log"]
    if not log:
        return "No changes yet."
    return f"{len(log)} change(s):\n" + "\n".join(log[-300:])


def t_save(a):
    b = _book()
    name = (a.get("file_name") or "").strip() or b["name"]
    if not name.lower().endswith((".xlsx", ".xlsm")):
        name += ".xlsm" if b["vba"] else ".xlsx"
    try:                                          # Excel recalculates every formula on open
        b["wb"].calculation.fullCalcOnLoad = True
    except Exception:
        pass
    buf = io.BytesIO()
    b["wb"].save(buf)
    data = buf.getvalue()
    try:                                          # prove the file opens before handing it over
        openpyxl.load_workbook(io.BytesIO(data), data_only=False, keep_vba=b["vba"])
    except Exception as e:
        return f"The saved file didn't reopen cleanly ({type(e).__name__}) — not handed over."
    b["saved"] = (name, data)
    return (f"Saved '{name}' ({len(data) // 1024} KB, {len(b['log'])} change(s)). A download "
            "button will appear under your reply. Formulas recalculate when Paul opens it in Excel.")


RUN = {"excel_info": t_info, "excel_read": t_read, "excel_find": t_find, "excel_write": t_write,
       "excel_fill_formula": t_fill_formula, "excel_remove_row": t_remove_row,
       "excel_open_row": t_open_row, "excel_copy_row": t_copy_row, "excel_count": t_count,
       "excel_layout": t_set_format, "excel_undo": t_undo, "excel_changes": t_changes,
       "excel_save": t_save}


def handles(name):
    return name in RUN


def run(name, args):
    if not is_open():
        return "No workbook is open. Ask Paul to attach the .xlsx with ＋."
    try:
        return RUN[name](args or {})
    except KeyError as e:
        return f"Missing input {e}."
    except Exception as e:
        return f"Couldn't do that: {e}"


_S = {"type": "string"}
_SHEET = {"type": "string", "description": "Tab name exactly as shown, e.g. 'EPR Master Tracker'"}
_BLOCK = {"sheet": _SHEET, "row": {"type": "integer"},
          "last_row": {"type": "integer", "description": "Last row of the data block (e.g. 44 on the Master)"},
          "first_col": {"type": "string", "description": "First column of the data block, default A"},
          "last_col": {"type": "string", "description": "Last column of the data block, e.g. AA"}}

TOOLS = [
    {"name": "excel_info", "description": "List the open workbook's tabs, sizes, freeze panes and print areas.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "excel_read", "description": "Read cells with their FORMULAS and last saved values. Use before any edit.",
     "input_schema": {"type": "object", "properties": {"sheet": _SHEET, "range": {
         "type": "string", "description": "e.g. 'A4:AA44' or 'T5:T44'"}}, "required": ["sheet", "range"]}},
    {"name": "excel_find", "description": "Find every cell containing some text (e.g. an EPR code) on one tab or all tabs.",
     "input_schema": {"type": "object", "properties": {"text": _S, "sheet": _SHEET}, "required": ["text"]}},
    {"name": "excel_write", "description": (
        "Write cells. Values: '=...' is a formula; 'MM/DD/YYYY' becomes a real date; numbers become "
        "numbers; '85%' a percent; '' clears; 'text:...' forces text. All-or-nothing: a bad date "
        "changes nothing. Cell formatting is kept."),
     "input_schema": {"type": "object", "properties": {"sheet": _SHEET, "cells": {
         "type": "array", "items": {"type": "object", "properties": {"cell": _S, "value": _S},
                                    "required": ["cell", "value"]}}}, "required": ["sheet", "cells"]}},
    {"name": "excel_fill_formula", "description": "Copy the formula in one cell into a range, adjusting row/column references (like dragging it down in Excel).",
     "input_schema": {"type": "object", "properties": {"sheet": _SHEET, "from_cell": _S, "to_range": _S},
                      "required": ["sheet", "from_cell", "to_range"]}},
    {"name": "excel_remove_row", "description": (
        "Take one record out of a list WITHOUT deleting the row (Paul's rule): values below shift up "
        "inside the block and the last row is blanked; formatting stays put; formulas re-pointed."),
     "input_schema": {"type": "object", "properties": _BLOCK, "required": ["sheet", "row", "last_row", "last_col"]}},
    {"name": "excel_open_row", "description": "Make an empty row inside a list (e.g. to insert by Date Received order): values from that row down shift down one; last_row must be empty.",
     "input_schema": {"type": "object", "properties": _BLOCK, "required": ["sheet", "row", "last_row", "last_col"]}},
    {"name": "excel_copy_row", "description": "Copy one row's values to another tab using a column map {source_col: target_col} — e.g. moving an EPR from the Master to Completed.",
     "input_schema": {"type": "object", "properties": {
         "from_sheet": _SHEET, "from_row": {"type": "integer"}, "to_sheet": _SHEET, "to_row": {"type": "integer"},
         "column_map": {"type": "object", "additionalProperties": {"type": "string"}}},
         "required": ["from_sheet", "from_row", "to_sheet", "to_row", "column_map"]}},
    {"name": "excel_count", "description": "Count filled cells in a column range (optionally only those equal to some text). Use to check totals after edits — formulas don't recalculate until Excel opens the file.",
     "input_schema": {"type": "object", "properties": {"sheet": _SHEET, "column": _S, "first_row": {"type": "integer"},
                                                       "last_row": {"type": "integer"}, "equals": _S},
                      "required": ["sheet", "column", "first_row", "last_row"]}},
    {"name": "excel_layout", "description": "Reset freeze panes and/or print area on a tab.",
     "input_schema": {"type": "object", "properties": {"sheet": _SHEET, "freeze_panes": _S, "print_area": _S},
                      "required": ["sheet"]}},
    {"name": "excel_undo", "description": "Undo the last edit step.", "input_schema": {"type": "object", "properties": {}}},
    {"name": "excel_changes", "description": "List every change made so far (for the summary to Paul).",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "excel_save", "description": "Save the edited workbook as a new file for Paul to download. Only after every check passes.",
     "input_schema": {"type": "object", "properties": {"file_name": {
         "type": "string", "description": "e.g. \"Paul's Master EPR Tracker WE 12-06-2026 Rev 1.xlsx\""}}}},
]


# ---------------------------------------------------------------- brain notes
EDIT_NOTE = """
EXCEL EDITING: Paul attached {name}. You have a working copy and the excel_* tools, so you CAN
change it and hand back a new file — never tell Paul you can't edit or send back his workbook.
When he asks you to update, fix or reconcile it: read the cells you'll touch (excel_read shows
formulas), make the changes, re-read to check them, run excel_count checks, then excel_save with
the next revision in the file name (Rev 0 → Rev 1). If a fix depends on something only Paul knows
(a real date from the source EPR, a judgment call), do the rest and list those as questions —
don't guess. End with a short list of what you changed (excel_changes) and what still needs him.
"""

EPR_RULES = """
PAUL'S EPR TRACKER RULES (follow exactly; these come from Paul's own decisions):
- Weekly order: update the Folder tab first → reconcile the Master → move completions to the
  Completed tab → move Folder-Extended EPRs into the DJ Summary EXPIRING SOON block → renumber the
  Master → rebuild DJ Summary → check balance → save as the next revision.
- An EPR leaves the Master ONLY when its Excavation End Date (Master col Y) is filled and the Folder
  confirms completion. Expired, 100% signed, or "Job Completed" are NOT proof. Expired-but-open
  EPRs get flagged for Paul, never closed out by you.
- Cancelled EPRs go to the Completed tab. EPRs checked Extended on the Folder leave the Master and
  live in the DJ Summary EXPIRING SOON block. Folder Extended count must equal EXPIRING SOON rows.
- Balance: Folder total = Master + Completed + EXPIRING SOON rows.
- Completed tab column map from the Master (a straight copy misfiles fields): Master A-N → same;
  R→O (Date Issued), X→P (Exc Start), Y→Q (Exc End), U→R (Ext Date), V→S (Ext End), T="Yes" (Job
  Completed), Q→U (Progress %), O→V (EPR Status), P→W (EPR Completed), AA→X (File Path).
  Check the header row first; if headers don't match this map, stop and ask Paul.
- Insert moved EPRs on the Completed tab in Date Received order (excel_open_row), not at the end.
  A finished extended EPR reads EPR Status "Completed", not "Extended".
- Never delete rows: use excel_remove_row (value shift), then renumber the Master # column.
  Master capacity is rows 5-44.
- Master cols T and W (Days Remaining) must be live formulas that reference their own row — after
  any row move, re-check them. EXPIRING SOON Days Remaining are live formulas too.
- DJ Summary counts of the Folder start at row 5 (row 4 is the header). Master/Completed counts are
  keyed on Description (col C), not EPR ID. Weekly rows are never deleted (MONTHLY TOTAL rows sum
  them) — closed months are grouped/hidden instead. Weeks end on Sunday.
- Date Received legitimately differs between tabs — never "align" the Completed tab to the Folder.
  Missing dates on the Completed tab are marked "Not Recorded", not invented.
- Folder Extended flag is current status: clear it when the work is finished (leaving Completed).
  An extended EPR still being signed is Extended ONLY, not also In Progress.
- Do NOT add or restore a "Guide & Change Log" tab — Paul keeps it out on purpose.
- Keep the current look (fonts, colors, banding). Reset freeze panes and print areas if they drifted.
"""


def system_note():
    b = _book()
    if not b:
        return ""
    note = EDIT_NOTE.format(name=b["name"])
    names = " ".join(b["wb"].sheetnames).lower()
    if "epr" in names or "epr" in b["name"].lower():
        note += EPR_RULES
    return note
