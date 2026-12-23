"""Troy makes files and small apps — HTML pages, single-file apps, scripts — like Claude does.

Tools for Troy's brain:
  make_file   write a whole new file (HTML app, .py script, .md, .csv, .json, .svg ...)
  edit_file   change a file by exact find-and-replace (each 'old' must appear once) and save
              it as a new revision — works on files Troy made AND on Paul's own HTML/code
              files, using the FULL original (embedded pictures and map data kept intact)
  read_file   read lines of one of those files (to copy exact text before editing)
  list_files  what's available this visit

Made files show under Troy's reply with a Download button; HTML and SVG also get a live
"Try it" preview right in the chat. Nothing runs on Paul's computer by itself.
"""

import re

from troy_visit import visit_dict, visit_list

MAX_FILE_CHARS = 3_000_000
TEXT_TYPES = {".html": "text/html", ".htm": "text/html", ".py": "text/x-python",
              ".js": "text/javascript", ".css": "text/css", ".md": "text/markdown",
              ".txt": "text/plain", ".csv": "text/csv", ".json": "application/json",
              ".svg": "image/svg+xml", ".xml": "application/xml", ".bat": "text/plain",
              ".ps1": "text/plain"}
_files = visit_dict("troy_files_open")     # name -> text (Paul's code files + files Troy made), this visit
_made = visit_list("troy_files_made")      # [(name, bytes, mime)] made this turn


def mime_for(name):
    for ext, m in TEXT_TYPES.items():
        if name.lower().endswith(ext):
            return m
    return "text/plain"


def remember(name, data):
    """Keep the full original of a code/HTML file Paul sent."""
    text = data.decode("utf-8", "replace") if isinstance(data, bytes) else str(data)
    _files[name] = text[:MAX_FILE_CHARS]
    while len(_files) > 30:
        _files.pop(next(iter(_files)))


def take_made():
    out = list(_made)
    _made.clear()
    return out


def handles(name):
    return name in ("make_file", "edit_file", "read_file", "list_files")


def _clean_name(name, default="troy_app.html"):
    name = re.sub(r'[\\/:*?"<>|]', "_", str(name or default)).strip() or default
    return name if "." in name else name + ".html"


def _find(name):
    if name in _files:
        return name
    low = str(name or "").lower()
    for k in reversed(list(_files)):
        if k.lower() == low or low in k.lower():
            return k
    raise KeyError(f"no file named '{name}'. Files this visit: {', '.join(_files) or 'none'}")


def _next_rev(name):
    """my_app.html -> my_app_Rev_1.html; my_app_Rev_4.html -> my_app_Rev_5.html"""
    stem, dot, ext = name.rpartition(".")
    m = re.search(r"(.*?[ _-]Rev[ _-]?)(\d+)$", stem, re.I)
    stem = f"{m.group(1)}{int(m.group(2)) + 1}" if m else f"{stem}_Rev_1"
    return f"{stem}.{ext}" if dot else stem


def _deliver(name, text):
    _files[name] = text
    _made.append((name, text.encode("utf-8"), mime_for(name)))


def make_file(a):
    name = _clean_name(a.get("filename"))
    text = str(a.get("content") or "")
    if not text.strip():
        return "The file is empty — put the whole file in content."
    if len(text) > MAX_FILE_CHARS:
        return "Too big for one file."
    _deliver(name, text)
    lines = text.count("\n") + 1
    extra = " It also has a live Try-it preview in the chat." if name.lower().endswith((".html", ".htm", ".svg")) else ""
    return (f"Made {name} ({lines} lines, {len(text) / 1024:.0f} KB). It shows under your reply with a "
            f"Download button.{extra} You haven't run it — don't claim it was tested.")


def edit_file(a):
    src = _find(a.get("filename"))
    text = _files[src]
    edits = a.get("edits") or []
    if not edits:
        return "No edits given."
    for i, e in enumerate(edits, 1):
        old, new = str(e.get("old", "")), str(e.get("new", ""))
        n = text.count(old) if old else 0
        if n != 1:
            return (f"Edit {i} not applied (nothing changed): its 'old' text appears {n} times in {src}. "
                    "Use read_file to copy the exact text, with enough around it to be unique.")
        text = text.replace(old, new, 1)
    name = _clean_name(a.get("new_filename") or _next_rev(src))
    _deliver(name, text)
    return (f"Saved {name} from {src} with {len(edits)} change(s). Everything else in the file is "
            "exactly as it was (embedded pictures and data kept). It shows under your reply with a "
            "Download button. You haven't run it — don't claim it was tested.")


def read_file(a):
    src = _find(a.get("filename"))
    lines = _files[src].split("\n")
    find = a.get("find")
    if find:
        hits = [i for i, l in enumerate(lines) if find.lower() in l.lower()][:40]
        if not hits:
            return f"'{find}' isn't in {src}."
        return "\n".join(f"{i + 1}: {lines[i][:400]}" for i in hits)
    start = max(1, int(a.get("start_line") or 1))
    end = min(len(lines), int(a.get("end_line") or start + 199), start + 399)
    body = "\n".join(f"{i}: {lines[i - 1][:2000]}" for i in range(start, end + 1))
    return f"{src} — lines {start}-{end} of {len(lines)}:\n{body}"


def list_files(_a):
    if not _files:
        return "No HTML/code files this visit yet."
    return "\n".join(f"{k}: {v.count(chr(10)) + 1} lines, {len(v) / 1024:.0f} KB" for k, v in _files.items())


def run(name, args):
    try:
        return {"make_file": make_file, "edit_file": edit_file, "read_file": read_file,
                "list_files": list_files}[name](args or {})
    except KeyError as e:
        return f"Couldn't: {e}"
    except Exception as e:
        return f"Couldn't do that: {e}"


TOOLS = [
    {"name": "make_file", "description": (
        "Create a NEW file for Paul: a single-file HTML app or page (HTML+CSS+JS all in one file, "
        "works offline by opening it), a Python script, Markdown, CSV, JSON, SVG... Put the COMPLETE "
        "file in content. It appears under your reply with Download and (for HTML/SVG) a live preview."),
     "input_schema": {"type": "object", "properties": {
         "filename": {"type": "string", "description": "e.g. pipe_footage_calculator.html or rename_photos.py"},
         "content": {"type": "string", "description": "the whole file"}},
         "required": ["filename", "content"]}},
    {"name": "edit_file", "description": (
        "Change an existing file (one Paul sent this visit, or one you made) with exact find-and-replace, "
        "and save it as the next revision (name_Rev_N+1). Use this instead of rewriting big files — it keeps "
        "embedded pictures/data that were cut from what you were shown. Each 'old' must appear exactly once."),
     "input_schema": {"type": "object", "properties": {
         "filename": {"type": "string"},
         "edits": {"type": "array", "items": {"type": "object", "properties": {
             "old": {"type": "string"}, "new": {"type": "string"}}, "required": ["old", "new"]}},
         "new_filename": {"type": "string", "description": "optional; default is the next Rev number"}},
         "required": ["filename", "edits"]}},
    {"name": "read_file", "description": "Read lines of a file (by line range, or every line containing 'find') to copy exact text before edit_file.",
     "input_schema": {"type": "object", "properties": {
         "filename": {"type": "string"}, "find": {"type": "string"},
         "start_line": {"type": "integer"}, "end_line": {"type": "integer"}}, "required": ["filename"]}},
    {"name": "list_files", "description": "List the HTML/code files available this visit.",
     "input_schema": {"type": "object", "properties": {}}},
]

SYSTEM_NOTE = """
FILES AND SMALL APPS: You can build things for Paul like Claude does. When he asks for an app, tool,
calculator, page or program, BUILD it with make_file (for a new app, first ask the short questions
under BEFORE BUILDING A NEW APP) — usually one self-contained HTML file (HTML, CSS
and JavaScript together, no outside links needed, works offline on phone or laptop, clean and easy to
read, big tap targets). Python scripts when he wants something to run on his laptop. Don't paste long
code into the chat — make the file. To change one of his files or one you made, use edit_file
(read_file first to copy exact text); keep Rev numbers going up. Real photos only, no cartoon
characters, unless it's for kids. After building, say in a few lines what it does and how to open
it, and say plainly that you haven't run it yourself — he should give it a quick try.
"""


def selftest():
    _files.clear()
    _made.clear()
    assert make_file({"filename": "calc", "content": "<html><body><b>Hi</b></body></html>"}).startswith("Made calc.html")
    remember("map_Rev_4.html", b"<html>\n<img src='data:image/png;base64,AAAA'>\n<h1>Old title</h1>\n</html>")
    r = edit_file({"filename": "map_Rev_4", "edits": [{"old": "Old title", "new": "New title"}]})
    assert r.startswith("Saved map_Rev_5.html"), r
    assert "data:image/png;base64,AAAA" in _files["map_Rev_5.html"] and "New title" in _files["map_Rev_5.html"]
    assert "appears 0 times" in edit_file({"filename": "calc.html", "edits": [{"old": "zzz", "new": "y"}]})
    assert "3:" in read_file({"filename": "map_Rev_5.html", "find": "title"})
    assert len(take_made()) == 2 and not take_made()
    return "troy_files: 6/6 passed"


if __name__ == "__main__":
    print(selftest())
