"""Self-test for troy_excel.py — run:  python troy_excel_selftest.py
Builds a small made-up tracker (no real EPR data), runs every tool, and checks the results."""

import io
from datetime import datetime

import openpyxl

import troy_excel as tx

tx._STATE = {}          # test outside Streamlit
ok = fail = 0


def check(name, cond):
    global ok, fail
    print(("PASS " if cond else "FAIL ") + name)
    ok, fail = ok + bool(cond), fail + (not cond)


wb = openpyxl.Workbook()
m = wb.active
m.title = "EPR Master Tracker"
m["A4"], m["B4"], m["C4"], m["R4"], m["S4"], m["T4"], m["Y4"] = "#", "EPR ID", "Description", "Issued", "Ext End", "Days", "Exc End"
for i, (code, desc) in enumerate([("AAA1", "Test one"), ("BBB2", "Test two"), ("CCC3", "Test three")]):
    r = 5 + i
    m[f"A{r}"], m[f"B{r}"], m[f"C{r}"] = i + 1, code, desc
    m[f"R{r}"] = datetime(2026, 11, 1 + i)
    m[f"T{r}"] = 12                                   # stale typed number
m["Y6"] = datetime(2026, 12, 1)                       # BBB2 finished
c = wb.create_sheet("EPR's Completed")
c["A4"], c["C4"], c["O4"], c["Q4"] = "#", "Description", "Date Issued", "Exc End"
c["A5"], c["C5"] = 1, "Old job"
buf = io.BytesIO()
wb.save(buf)

check("opens", tx.open_workbook("Test Tracker Rev 0.xlsx", buf.getvalue()) is None)
check("EPR rules added for an EPR workbook", "EXCAVATION END DATE" in tx.system_note().upper())
check("find", "EPR Master Tracker!B6" in tx.run("excel_find", {"text": "bbb2"}))
check("bad date refused, nothing changed",
      "isn't a real date" in tx.run("excel_write", {"sheet": "EPR Master Tracker",
                                                   "cells": [{"cell": "Y5", "value": "7/00/2026"}]})
      and tx._book()["wb"]["EPR Master Tracker"]["Y5"].value is None)
tx.run("excel_write", {"sheet": "EPR Master Tracker",
                       "cells": [{"cell": "T5", "value": '=IF(ISNUMBER(S5),S5-TODAY(),"")'}]})
tx.run("excel_fill_formula", {"sheet": "EPR Master Tracker", "from_cell": "T5", "to_range": "T6:T7"})
ws = tx._book()["wb"]["EPR Master Tracker"]
check("formula filled with own-row refs", ws["T7"].value == '=IF(ISNUMBER(S7),S7-TODAY(),"")')
tx.run("excel_copy_row", {"from_sheet": "EPR Master Tracker", "from_row": 6, "to_sheet": "EPR's Completed",
                          "to_row": 6, "column_map": {"C": "C", "R": "O", "Y": "Q"}})
cs = tx._book()["wb"]["EPR's Completed"]
check("row copied with column map", cs["C6"].value == "Test two" and cs["Q6"].value == datetime(2026, 12, 1)
      and cs["O6"].value == datetime(2026, 11, 2))
tx.run("excel_remove_row", {"sheet": "EPR Master Tracker", "row": 6, "last_row": 44, "last_col": "Y"})
check("row removed by shifting up", ws["B6"].value == "CCC3" and ws["B7"].value is None)
check("shifted formula re-pointed to its new row", ws["T6"].value == '=IF(ISNUMBER(S6),S6-TODAY(),"")')
check("count", tx.run("excel_count", {"sheet": "EPR Master Tracker", "column": "C",
                                      "first_row": 5, "last_row": 44}).startswith("2 cell"))
tx.run("excel_open_row", {"sheet": "EPR's Completed", "row": 5, "last_row": 44, "last_col": "Q"})
check("open row shifts down", cs["C5"].value is None and cs["C6"].value == "Old job" and cs["C7"].value == "Test two")
tx.run("excel_undo", {})
check("undo", tx._book()["wb"]["EPR's Completed"]["C5"].value == "Old job")
check("changes listed", "change(s)" in tx.run("excel_changes", {}))
tx.run("excel_layout", {"sheet": "EPR Master Tracker", "freeze_panes": "C5", "print_area": "A1:Y44"})
check("save", "Saved" in tx.run("excel_save", {"file_name": "Test Tracker Rev 1"}))
name, data = tx.take_saved()
re = openpyxl.load_workbook(io.BytesIO(data))
check("saved file reopens with edits", name == "Test Tracker Rev 1.xlsx"
      and re["EPR Master Tracker"]["B6"].value == "CCC3" and re["EPR Master Tracker"].freeze_panes == "C5")
check("original untouched", openpyxl.load_workbook(io.BytesIO(buf.getvalue()))["EPR Master Tracker"]["B6"].value == "BBB2")
# ---- Folder lock + weekly check (lessons from WE 12/06/2026), made-up data ----
fw = openpyxl.Workbook()
fd = fw.active; fd.title = "DJ Summary"
fd["A2"] = "Rev 0"; fd["A10"] = "December 06, 2026"; fd["E10"] = "—"; fd["A20"] = "EPR Code"
fm = fw.create_sheet("EPR Master Tracker"); fm["A2"] = "Rev 0"; fm["C5"] = "Job A"
ff = fw.create_sheet("2026 EPR's FOLDER"); ff["A3"] = "As of 12/01/2026"
ff["A5"], ff["B5"], ff["C5"], ff["E5"] = 1, "EPR AAA1 Job A Pat 12-01-2026", datetime(2026, 12, 1), "✔"
ff["A6"], ff["B6"], ff["C6"], ff["E6"] = 2, "EPR BBB2 Job B Pat 12-02-2026", datetime(2026, 12, 2), "✔"
fc = fw.create_sheet("EPR's Completed"); fc["A2"] = "Rev 0"
fb = io.BytesIO(); fw.save(fb)
tx.open_workbook("Test Folder Rev 0.xlsx", fb.getvalue())
check("Folder date locked", "never changes" in tx.run("excel_write", {"sheet": "2026 EPR's FOLDER",
      "cells": [{"cell": "C6", "value": "11/23/2026"}]}))
check("Folder text locked", "never changes" in tx.run("excel_write", {"sheet": "2026 EPR's FOLDER",
      "cells": [{"cell": "B5", "value": "edited"}]}))
check("Folder rows can't shift", "Paul's log" in tx.run("excel_remove_row", {"sheet": "2026 EPR's FOLDER",
      "row": 5, "last_row": 20, "last_col": "J"}))
check("new Folder row allowed", "Wrote" in tx.run("excel_write", {"sheet": "2026 EPR's FOLDER",
      "cells": [{"cell": "C7", "value": "12/03/2026"}]}))
tx.run("excel_write", {"sheet": "2026 EPR's FOLDER", "cells": [{"cell": "C7", "value": ""}]})
rep = tx.run("excel_epr_check", {})
check("check finds missing Master row", "OUT OF BALANCE: Master 1 + Completed 0 + Extended 0 = 1 vs Folder 2" in rep)
check("check finds blank week IDs", "week ending 12/06" in rep and "[1, 2]" in rep)

print(f"\n{ok} passed, {fail} failed")
raise SystemExit(1 if fail else 0)
