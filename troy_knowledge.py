"""Troy's knowledge packs — background on Paul's projects, so Troy knows what he's talking about.

A knowledge pack is a plain Markdown (.md) or text file about one project, e.g. the
API Plant Map Editor. The first lines can say when Troy should read it:

    title: API Plant Map Editor
    keywords: map editor, api map, line id, plant grid, underground

Troy always sees the list of pack titles. When Paul's recent messages mention one of a
pack's keywords (or its title), the whole pack goes into Troy's instructions for that reply.

Where packs are kept — NEVER in Troy's public code repo (plant details stay private):
  * the PRIVATE memory repo (TROY_MEMORY_REPO), folder knowledge/ — phone + laptop share them;
  * a local folder troy_knowledge/ next to app.py (git-ignored) — laptop only.
Paul adds or removes packs in the sidebar under "Troy's knowledge".
"""

import base64
import os
import re
from pathlib import Path

LOCAL_DIR = Path(__file__).parent / "troy_knowledge"
REPO_DIR = "knowledge"
MAX_PACK_CHARS = 40_000      # one pack
MAX_LOADED_CHARS = 60_000    # all packs sent with one reply
_NAME_OK = re.compile(r"[^A-Za-z0-9 ._-]")


def safe_name(name):
    name = _NAME_OK.sub("", Path(name or "pack.md").name).strip() or "pack.md"
    return name if name.lower().endswith((".md", ".txt")) else name + ".md"


def parse(name, text):
    """-> {name, title, keywords, text}"""
    text = (text or "")[:MAX_PACK_CHARS]
    title, keywords = Path(name).stem.replace("_", " ").replace("-", " "), []
    for line in text.splitlines()[:12]:
        low = line.strip().lower()
        if low.startswith("title:"):
            title = line.split(":", 1)[1].strip() or title
        elif low.startswith("keywords:"):
            keywords = [k.strip().lower() for k in line.split(":", 1)[1].split(",") if k.strip()]
    return {"name": name, "title": title, "keywords": keywords, "text": text}


# ---- loading / saving -------------------------------------------------------
# Extra places Troy reads knowledge packs from on the laptop (Dec 21, 2026):
# Paul's work folders on H: (backup drive) and D: (Troy's drive). If the same pack
# is in more than one place, the NEWEST copy wins, so an update on H: is never missed.
DRIVE_DIRS = [Path(d) for d in (os.environ.get("TROY_KNOWLEDGE_DIRS") or
              "H:\\Paul Projects\\04 Troy\\troy_knowledge;"
              "H:\\Paul Projects\\04 Troy;"
              "D:\\Paul Projects\\04 Troy\\troy_knowledge;"
              "D:\\Troy\\Files\\Map Editor QA").split(";") if d.strip()]


def _dir_ok(d):
    try:
        return d.is_dir()
    except OSError:
        return False


def load_local():
    best = {}
    dirs = [(LOCAL_DIR, "laptop")]
    if os.name == "nt" or os.environ.get("TROY_KNOWLEDGE_DIRS"):
        dirs += [(d, str(d)) for d in DRIVE_DIRS]
    for d, where in dirs:
        if not _dir_ok(d):
            continue
        try:
            files = sorted(d.iterdir())
        except OSError:
            continue
        for p in files:
            try:
                if p.suffix.lower() not in (".md", ".txt") or not p.is_file():
                    continue
                if p.name.lower() in ("readme.txt", "00 read me.txt"):
                    continue
                mt = p.stat().st_mtime
                key = p.name.lower()
                if key in best and best[key][0] >= mt:
                    continue
                best[key] = (mt, dict(parse(p.name, p.read_text("utf-8", "replace")), where=where))
            except OSError:
                pass
    return [best[k][1] for k in sorted(best)]


def load_repo(sync):
    """sync = troy_memory.Sync (already checked private). [] if the folder isn't there."""
    if not sync:
        return []
    sync.check_private()
    listing = sync._req("GET", f"/contents/{REPO_DIR}") or []
    packs = []
    for item in listing if isinstance(listing, list) else []:
        name = item.get("name", "")
        if item.get("type") != "file" or not name.lower().endswith((".md", ".txt")):
            continue
        d = sync._req("GET", f"/contents/{REPO_DIR}/{name}")
        if d and d.get("content"):
            text = base64.b64decode(d["content"]).decode("utf-8", "replace")
            packs.append(dict(parse(name, text), where="synced", sha=d.get("sha")))
    return packs


def load_all(sync=None):
    """Synced packs win over a laptop pack with the same file name."""
    out, seen = [], set()
    for p in (load_repo(sync) if sync else []) + load_local():
        if p["name"].lower() not in seen:
            seen.add(p["name"].lower())
            out.append(p)
    return out


def save(name, text, sync=None):
    """Save a pack. Returns where it went ('synced' or 'laptop')."""
    name = safe_name(name)
    text = text[:MAX_PACK_CHARS]
    if sync:
        sync.check_private()
        old = sync._req("GET", f"/contents/{REPO_DIR}/{name}")
        body = {"message": f"Troy knowledge: {name}",
                "content": base64.b64encode(text.encode("utf-8")).decode()}
        if old and old.get("sha"):
            body["sha"] = old["sha"]
        sync._req("PUT", f"/contents/{REPO_DIR}/{name}", body)
        return "synced"
    LOCAL_DIR.mkdir(exist_ok=True)
    (LOCAL_DIR / name).write_text(text, "utf-8")
    return "laptop"


def remove(pack, sync=None):
    if pack.get("where") == "synced" and sync:
        sync._req("DELETE", f"/contents/{REPO_DIR}/{pack['name']}",
                  {"message": f"Troy knowledge: remove {pack['name']}", "sha": pack.get("sha")})
    else:
        (LOCAL_DIR / pack["name"]).unlink(missing_ok=True)


# ---- what goes into Troy's instructions -------------------------------------
def matches(pack, recent_text):
    t = (recent_text or "").lower()
    if not t:
        return False
    words = pack["keywords"] + [pack["title"].lower()]
    return any(w and w in t for w in words)


def system_note(packs, recent_text):
    if not packs:
        return ""
    out = ["", "PAUL'S PROJECT KNOWLEDGE PACKS (background he gave you so you know what he means):"]
    out += [f"- {p['title']}" + (f" (keywords: {', '.join(p['keywords'][:8])})" if p["keywords"] else "")
            for p in packs]
    used, budget = [], MAX_LOADED_CHARS
    for p in packs:
        if matches(p, recent_text) and len(p["text"]) <= budget:
            used.append(p)
            budget -= len(p["text"])
    if used:
        out.append("Paul is talking about the project(s) below. Use this background; trust what "
                   "Paul says now over the pack if they differ, and say so when something in the "
                   "pack looks out of date. Never claim you ran or tested his editor yourself.")
        for p in used:
            out += ["", f"===== {p['title']} =====", p["text"].strip(), f"===== end {p['title']} ====="]
    else:
        out.append("If Paul brings up one of these, its full background loads with his next message.")
    return "\n".join(out) + "\n"


def selftest():
    p = parse("api_plant_map_editor.md", "title: API Plant Map Editor\nkeywords: map editor, line id\n\nBody")
    assert p["title"] == "API Plant Map Editor" and p["keywords"] == ["map editor", "line id"]
    assert matches(p, "can you fix the Map Editor line?") and not matches(p, "hello")
    assert "Body" in system_note([p], "open the api plant map editor")
    assert "Body" not in system_note([p], "what's the weather")
    assert safe_name("../../evil/../x.html") == "x.html.md"
    return "troy_knowledge: 5/5 passed"


if __name__ == "__main__":
    print(selftest())
