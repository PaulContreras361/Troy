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


AMBER = "FFFFE699"      # Paul's amber marker (missing/"Not Recorded" date) — belongs to its EPR


def _band(ws, ref):
    """The row's normal shading, read from column C (never carries a marker)."""
    return copy(ws[re.sub(r"[A-Z]+", "C", ref.upper(), count=1)].fill)


def _move_value(ws, src, dst):
    """Move one cell's content (formula shifted to its new row). Row shading stays put, but
    Paul's amber marker moves WITH its EPR (lesson from Rev 4, WE 12/06/2026)."""
    s_amber = ws[src].fill.fgColor.rgb == AMBER
    if s_amber:
        ws[dst].fill = copy(ws[src].fill)
    elif ws[dst].fill.fgColor.rgb == AMBER:
        ws[dst].fill = _band(ws, dst)
    v = ws[src].value
    if isinstance(v, str) and v.startswith("="):
        v = Translator(v, origin=src).translate_formula(dst)
    ws[dst].value = v
    if isinstance(v, datetime):
        ws[dst].number_format = ws[src].number_format


# ---------------------------------------------------------------- Paul's log is locked
def _is_folder(ws):
    return "FOLDER" in ws.title.upper()


def _locked(ws, ref):
    """Why Troy may not change this cell, or None. Lesson from WE 12/06/2026: Troy rewrote a
    Folder Date Received and the wording of two Folder entries. The Folder is Paul's own log
    of what came in and when; new EPRs may be added on empty rows, existing entries never change."""
    if not _is_folder(ws):
        return None
    col = re.sub(r"\d", "", ref).upper()
    row = int(re.sub(r"\D", "", ref) or 0)
    if row >= 5 and col in ("A", "B", "C") and ws[ref].value not in (None, ""):
        return (f"{ws.title}!{ref} is Paul's own log entry (#, description or Date Received) — "
                "Troy never changes existing Folder entries. If it looks wrong, ask Paul.")
    return None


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
        ref = str(e["cell"]).upper()
        why = _locked(ws, ref)
        if why:
            return why + " Nothing was changed."
        prepared.append((ref, v, fmt))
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
    if _is_folder(ws) and c1 <= 3:
        return "Troy never fills over the Folder's #, description or Date Received columns."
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
    if _is_folder(ws):
        raise ValueError("rows on the Folder are Paul's log — Troy never shifts or removes them")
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
        if ws.cell(last, c).fill.fgColor.rgb == AMBER:
            ws.cell(last, c).fill = _band(ws, ws.cell(last, c).coordinate)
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
        if ws.cell(row, c).fill.fgColor.rgb == AMBER:
            ws.cell(row, c).fill = _band(ws, ws.cell(row, c).coordinate)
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
    for d in cmap.values():
        why = _locked(dst, f"{d}{tr}")
        if why:
            return why + " Nothing was changed."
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


def _dj_sheet(wb):
    for ws in wb.worksheets:
        if "SUMMARY" in ws.title.upper():
            return ws
    return None


def _sheet_like(wb, *words):
    for ws in wb.worksheets:
        t = ws.title.upper()
        if all(w in t for w in words):
            return ws
    return None


def _week_end(label):
    try:
        return datetime.strptime(str(label).split("(")[0].strip(), "%B %d, %Y")
    except ValueError:
        return None


def t_epr_check(_):
    """Paul's weekly checks, run on the working copy — no Excel needed. Lessons from
    WE 12/06/2026 are built in (Folder dates vs DJ weekly IDs, layout drift, labels)."""
    from datetime import timedelta
    wb = _book()["wb"]
    F = _sheet_like(wb, "FOLDER")
    M = _sheet_like(wb, "MASTER")
    C = _sheet_like(wb, "COMPLETED")
    D = _dj_sheet(wb)
    if not all((F, M, C, D)):
        return "This doesn't look like Paul's EPR tracker (Folder / Master / Completed / DJ Summary tabs)."
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)

    def filled(v):
        return v not in (None, "") and str(v).strip() != ""

    problems, notes, pauls = [], [], []      # Troy must fix / FYI / Paul's call

    # The Folder must match the file Paul sent (Troy never edits existing entries)
    try:
        orig = openpyxl.load_workbook(io.BytesIO(_book()["orig"]))[F.title]
        for r in range(5, 216):
            for c in "ABC":
                a0, a1 = orig[f"{c}{r}"].value, F[f"{c}{r}"].value
                if filled(a0) and _show(a0) != _show(a1):
                    problems.append(f"Folder {c}{r} was changed from '{_show(a0)}' to '{_show(a1)}' — "
                                    "put Paul's entry back")
    except Exception:
        pass

    # Balance: Folder = Master + Completed + EXPIRING SOON
    folder_rows = [r for r in range(5, 216) if filled(F[f"B{r}"].value)]
    master_rows = [r for r in range(5, 45) if filled(M[f"C{r}"].value)]
    comp_rows = [r for r in range(5, 150) if filled(C[f"C{r}"].value)]
    hdr = next((r for r in range(1, D.max_row + 1) if str(D[f"A{r}"].value).strip().upper() == "EPR CODE"), None)
    es_rows = []
    if hdr:
        r = hdr + 1
        while filled(D[f"A{r}"].value):
            es_rows.append(r)
            r += 1
    total = len(master_rows) + len(comp_rows) + len(es_rows)
    line = (f"Master {len(master_rows)} + Completed {len(comp_rows)} + Extended {len(es_rows)} = {total} "
            f"vs Folder {len(folder_rows)}")
    (notes if total == len(folder_rows) else problems).append(
        ("BALANCED: " if total == len(folder_rows) else "OUT OF BALANCE: ") + line)

    # Folder status buckets
    cols = dict(zip("DEFGHI", ["Began", "In Progress", "Completed", "Extended", "Hold", "Cancel"]))
    counts = {n: 0 for n in cols.values()}
    for r in folder_rows:
        flags = [n for c, n in cols.items() if filled(F[f"{c}{r}"].value)]
        if "Extended" in flags:
            flags = [f for f in flags if f != "Completed"]          # Completed excludes Extended
        if len(flags) != 1:
            problems.append(f"Folder row {r} (#{F[f'A{r}'].value}) has {len(flags) or 'no'} status marks: {flags}")
        for f in flags:
            counts[f] += 1
    notes.append("Folder statuses: " + ", ".join(f"{k} {v}" for k, v in counts.items() if v))
    if counts["Extended"] != len(es_rows):
        problems.append(f"Folder Extended {counts['Extended']} ≠ EXPIRING SOON rows {len(es_rows)}")

    # Completions waiting to move (only a filled Excavation End Date counts)
    for r in master_rows:
        if filled(M[f"Y{r}"].value):
            code = re.sub(r"[^A-Z0-9]", "", str(M[f"B{r}"].value).upper())
            frow = next((fr for fr in folder_rows if code and code in
                         re.sub(r"[^A-Z0-9]", "", str(F[f"B{fr}"].value).upper())), None)
            done = frow and filled(F[f"F{frow}"].value) and not filled(F[f"G{frow}"].value)
            if done:
                problems.append(f"Master row {r} {M[f'B{r}'].value}: Excavation End Date filled and Folder "
                                f"#{F[f'A{frow}'].value} is Completed — move to Completed (Date Received order)")
            else:
                pauls.append(f"Master row {r} {M[f'B{r}'].value}: Excavation End Date filled but the Folder "
                             f"{'#' + str(F[f'A{frow}'].value) + ' is not marked Completed' if frow else 'entry was not found'}"
                             " — mark it Completed on the Folder so it can move?")

    # DJ weekly EPR ID lists must match the Folder's Date Received
    for r in range(1, D.max_row + 1):
        we = _week_end(D[f"A{r}"].value)
        if not we:
            continue
        start = we - timedelta(days=6)
        want = sorted(int(F[f"A{fr}"].value) for fr in folder_rows
                      if isinstance(F[f"C{fr}"].value, datetime) and start <= F[f"C{fr}"].value <= we
                      and str(F[f"A{fr}"].value).isdigit())
        have = sorted(int(n) for n in re.findall(r"#(\d+)", str(D[f"E{r}"].value or "")))
        if want != have and (want or have) and we >= datetime(2026, 11, 1):
            problems.append(f"DJ Summary row {r} (week ending {we:%m/%d}): IDs list {have or '—'} "
                            f"but the Folder's Date Received puts {want or 'nothing'} in that week")

    # Expired / expiring (extension end date wins when there is one)
    for r in master_rows:
        if filled(M[f"Y{r}"].value):
            continue                      # job finished: it's a move, not an expiry question
        if isinstance(M[f"U{r}"].value, datetime) and not isinstance(M[f"V{r}"].value, datetime):
            pauls.append(f"Master {M[f'B{r}'].value}: date {M[f'U{r}'].value:%m/%d} is in Extension Date (U) "
                         "but Extension End Date (V) is blank — is it the new end date?")
        end = M[f"V{r}"].value if isinstance(M[f"V{r}"].value, datetime) else M[f"S{r}"].value
        if isinstance(end, datetime):
            days = (end - today).days
            if days < 0:
                pauls.append(f"Master {M[f'B{r}'].value}: expired {end:%m/%d} ({-days} days) — close out or extend? (don't close it yourself)")
            elif days <= 14:
                notes.append(f"Master {M[f'B{r}'].value}: expires {end:%m/%d} ({days} days)")
    if hdr:
        for r in es_rows:
            e = D[f"E{r}"].value
            if isinstance(e, datetime) and (e - today).days <= 30:
                notes.append(f"EXPIRING SOON {D[f'A{r}'].value}: {e:%m/%d} ({(e - today).days} days)")
            elif not isinstance(e, datetime):
                notes.append(f"EXPIRING SOON {D[f'A{r}'].value}: no extension date ({e})")

    # New Master rows: blanks to ask Paul about
    for r in master_rows:
        blank = [h for h, c in (("Dept issuing", "G"), ("Contractor", "I"), ("Expiration", "S"),
                                ("File path", "AA")) if not filled(M[f"{c}{r}"].value)]
        if blank:
            pauls.append(f"Master row {r} {M[f'B{r}'].value}: blank {', '.join(blank)} — ask Paul, don't copy another row")

    # Master formulas and numbering (WE 12/13/2026: W11's formula was deleted; rows numbered 24-26 twice)
    for r in range(5, 45):
        for col, ref in (("T", "S"), ("W", "V")):
            f = M[f"{col}{r}"].value
            if not (isinstance(f, str) and f.startswith("=") and f"{ref}{r}" in f):
                problems.append(f"Master {col}{r}: Days Remaining formula missing or pointing at another row — "
                                f"copy the formula from {col}5 down (excel_fill_formula)")
    nums = [M[f"A{r}"].value for r in master_rows]
    if nums != list(range(1, len(master_rows) + 1)):
        problems.append(f"Master # column isn't 1-{len(master_rows)} in order — renumber it")
    cnums = [C[f"A{r}"].value for r in comp_rows]
    if cnums != list(range(1, len(comp_rows) + 1)):
        problems.append(f"Completed # column isn't 1-{len(comp_rows)} in order — renumber it")

    # Layout + labels (drift every week)
    for ws, want in ((F, "C5"), (M, "D5"), (C, "C5"), (D, "A5")):
        p = ws.sheet_view.pane
        split = (f"{get_column_letter(int(p.xSplit or 0) + 1)}{int(p.ySplit or 0) + 1}" if p else None)
        if split != want:
            problems.append(f"{ws.title}: frozen at {split}, should be {want} (excel_layout)")
    for ws, last in ((F, folder_rows[-1] if folder_rows else 5), (C, comp_rows[-1] if comp_rows else 5)):
        ref = ws.auto_filter.ref
        if ref and range_boundaries(ref)[3] < last:
            problems.append(f"{ws.title}: filter {ref} stops before the last row {last}")
    stamp = f"{today:%m/%d/%Y}"
    if stamp not in str(F["A3"].value):
        notes.append(f"Folder A3 'As of' isn't today's date ({stamp})")
    revs = {ws.title: re.findall(r"Rev\s*(\d+)", str(ws["A2"].value)) for ws in (D, M, C)}
    if len({tuple(v) for v in revs.values()}) > 1:
        problems.append(f"Rev labels don't match across tabs: {revs}")

    out = ["EPR CHECK — " + ("ALL CLEAR (nothing left for Troy to fix)" if not problems
                             else f"{len(problems)} problem(s) Troy must fix before saving")]
    out += ["✗ " + p for p in problems]
    if pauls:
        out += ["", "FOR PAUL TO DECIDE (list these in your reply):"] + ["? " + x for x in pauls]
    out += ["", "FYI:"] + ["• " + n for n in notes]
    return "\n".join(out)


RUN = {"excel_epr_check": t_epr_check, "excel_info": t_info, "excel_read": t_read, "excel_find": t_find, "excel_write": t_write,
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
    {"name": "excel_epr_check", "description": (
        "Run Paul's weekly EPR checks on the working copy: balance, Folder status buckets, "
        "Extended = EXPIRING SOON, completions waiting to move, DJ weekly ID lists vs Folder "
        "dates, expired/expiring EPRs, blanks on new Master rows, freeze panes, filters and labels. "
        "Run it FIRST (to see what needs doing) and LAST (before excel_save)."),
     "input_schema": {"type": "object", "properties": {}}},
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

LESSONS FROM CLAUDE'S REVIEW OF TROY'S WORK (WE 12/06/2026 — do not repeat these):
- NEVER change an existing Folder entry: not its #, its description text, or its Date Received.
  The Folder is Paul's log of when HE logged it (Troy wrongly changed HKC12 12/01 → 11/23 to match
  the Master, cut "Pablo Carrillo 12-01-2026" from one entry and invented "11-20-2026" on another).
  The tools now refuse it. If the Folder and Master disagree, report it — don't "fix" it.
- DJ Summary weekly "EPR ID" lists follow the Folder's Date Received (week ends Sunday). List
  every # received that week, e.g. "#116 HKC12, #117 HKC12-1, #118 CX0345S".
- A new EPR on the Folder that is missing from the Master gets a Master row (that part Troy got
  right). Fill only what the Folder or Paul gives you; leave the rest blank and list it as a
  question. Don't copy another row's department, expiration or file path without saying so.
- Amber cells are Paul's markers (missing date / "Not Recorded"), even on an empty cell. They
  belong to the EPR: when rows shift, the marker moves with it (the tools do this). A moved-in
  row gets amber only on its own blank O/P/Q dates ("Not Recorded"), never copied from a
  neighbor's marker.
- Paul's answers on extensions: the new end date goes in Extension End Date (V), not U; an
  extended EPR gets Extended checked on the Folder and moves to EXPIRING SOON (D = "Active since
  <Excavation Start>" or "Received <date>", F = live Days Remaining formula, G = "Extended").
- Paired EPRs are normal: a code with a "-1" (e.g. HKC12 and HKC12-1) is one project split into
  two EPRs. They may share both departments, the expiration date and the file path — that is
  correct (Paul confirmed 12/05/2026), not a copy error. Don't flag it.
- Every pass: Folder A3 "As of" = today; A2 on DJ Summary, Master and Completed = the new Rev;
  freeze panes Folder C5, Master D5, Completed C5, DJ Summary A5; filters reach the last row.
- Run excel_epr_check first and last. Save only when it says ALL CLEAR; put every "FOR PAUL TO
  DECIDE" item in your reply as a question (expired EPRs, blanks on new rows are his call).
- When Paul sends a revision corrected by Claude, compare it with yours and learn from the
  differences — Claude's corrections are added to these rules.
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
