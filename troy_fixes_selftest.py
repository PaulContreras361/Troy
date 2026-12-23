"""Proves the Dec 22, 2026 fixes stay fixed. Run: python troy_fixes_selftest.py (no keys, no cost)"""

import os
import re
import tempfile
from pathlib import Path

os.environ["TROY_DRIVE"] = os.environ["TROY_DRIVE_BACKUP"] = "no-drive-in-tests"   # never the real D: or H:

from streamlit.testing.v1 import AppTest  # noqa: E402

import troy_browser
import troy_doctor
import troy_drive

ok = fail = 0
SRC = (Path(__file__).resolve().parent / "app.py").read_text(encoding="utf-8")
FAKE = '''
from types import SimpleNamespace as NS
class B(NS):
    def model_dump(self, **k): return dict(self.__dict__)
def turn():
    st.session_state.claude_history = [{"role": "user", "content": "build a big app"}]
    st.session_state.tool_turn = {"kw": {"model": "m", "max_tokens": 9}, "extra": [], "system": "s",
                                  "files": [], "text": "", "on_text": None}
'''


def check(name, good):
    global ok, fail
    print(("PASS " if good else "FAIL ") + name)
    ok, fail = ok + bool(good), fail + (not good)


def page(extra):
    at = AppTest.from_string(SRC + extra, default_timeout=120).run()
    return [t.value for t in at.text] + ["CRASH " + str(e.value) for e in at.exception]


# 1. One visitor never sees another visitor's files
a = page('\ntroy_files.remember("private.html", b"<b>x</b>")\nst.text(troy_files.run("list_files", {}))')
b = page('\nst.text(troy_files.run("list_files", {}))')
check("a visitor sees his own files", "private.html" in a[0])
check("another visitor doesn't", "private.html" not in b[0])

# 2. Times print the same on Windows and Linux
check("time format works here", bool(re.fullmatch(r"\w{3} \d{1,2}:\d\d [AP]M", troy_doctor.when(1_790_000_000))))

# 3. A cut-off app is rebuilt in parts, never lost silently
out = page(FAKE + '''
n = {"i": 0}
def fake(**k):
    n["i"] += 1
    if n["i"] == 1:
        return NS(stop_reason="max_tokens", content=[B(type="tool_use", id="1", name="make_file", input={})])
    if n["i"] == 2:
        return NS(stop_reason="tool_use", content=[B(type="tool_use", id="2", name="make_file",
                  input={"filename": "a.html", "content": "<b>hi</b>"})])
    return NS(stop_reason="max_tokens", content=[B(type="text", text="Half an ans")])
globals()["claude_stream"] = fake
turn(); ans = run_claude_turn()
st.text(str(len(troy_files.take_made()))); st.text(ans)
''')
check("cut-off app is retried and made", out[0] == "1")
check("cut-off answer says so", "cut off" in out[1])

# 4. A job with too many steps stops with a plain message
out = page(FAKE + '''
globals()["claude_stream"] = lambda **k: NS(stop_reason="tool_use",
    content=[B(type="tool_use", id="1", name="list_files", input={})])
turn(); st.text(run_claude_turn())
''')
check("long job stops politely", "keep going" in out[0])

# 5. The remembered OpenAI key is kept
check("OpenAI key is remembered", 'k in ("claude", "gemini", "openai")' in SRC)


# 6. The browser asks before buttons that finish something
class W:
    refs = {1: {"kind": "button", "text": "Continue", "meta": ""}, 2: {"kind": "link", "text": "Continue reading", "meta": ""},
            3: {"kind": "button", "text": "Go", "meta": "submit"}, 4: {"kind": "button", "text": "Search", "meta": "submit"}}


troy_browser._W = W
asks = [troy_browser.needs_ok("browser_click", {"ref": i}) for i in (1, 2, 3, 4)]
check("browser asks at the right times", asks == [True, False, True, False])

# 7. Double-check wording is true after one pass
class _Msg:
    class messages:
        @staticmethod
        def create(**k):
            class R:
                content = [type("T", (), {"type": "text", "text":
                           '{"verdict":"fixed","corrected_answer":"5","problems":["was 4"]}'})()]
            return R
check("double-check note is accurate", troy_doctor.double_check(_Msg, "m", [], "q", "4", rounds=1)
      == ("5", "🔎 Double-checked against your file and fixed: was 4"))

# 8. Excel columns past Z are named correctly when read from the drive
import openpyxl  # noqa: E402

with tempfile.TemporaryDirectory() as tmp:
    wb = openpyxl.Workbook()
    wb.active["AB2"] = "hi"
    wb.save(Path(tmp) / "t.xlsx")
    check("column AB is called AB", "AB=hi" in troy_drive._read(Path(tmp) / "t.xlsx"))

print(f"\n{ok} passed, {fail} failed")
raise SystemExit(1 if fail else 0)
