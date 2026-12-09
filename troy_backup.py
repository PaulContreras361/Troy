"""Troy's backup brains — so he keeps answering when one AI is down or out of credit.

Order:  Claude (main)  →  Gemini (free key Troy already has)  →  OpenAI (only if OPENAI_API_KEY is set)

When Claude fails (credits out, busy, outage, key refused, network), Troy asks the next brain
with the same instructions, the recent chat, and Paul's files (photos and PDFs), and puts a
small note under the reply saying who answered. Backups do chat, questions and reading files;
the tools (building apps, GIFs, Excel edits, the drive) still need Claude.
"""

import base64
import json
import urllib.error
import urllib.request

GEMINI_MODELS = ("gemini-flash-latest", "gemini-3.5-flash", "gemini-2.5-flash",
                 "gemini-flash-lite-latest", "gemini-2.5-flash-lite")
OPENAI_MODELS = ("gpt-5.4-mini", "gpt-5.5", "gpt-5.4")   # first one that answers wins
HISTORY_TURNS = 16

BACKUP_NOTE = ("\n\nYOU ARE TROY'S BACKUP BRAIN right now (Claude couldn't answer). You can chat, answer "
               "and read Paul's files, but you can't build files or apps, make GIFs, edit Excel or use "
               "his drive this time — if he asks for those, say Claude is down and to try again shortly.")


def should_fall_back(e):
    """Claude errors where another brain can help. A 400 (bad request / file too big) won't be fixed
    by switching, so that one is reported instead."""
    code = getattr(e, "status_code", None)
    if code == 400:
        detail = str(getattr(e, "message", "") or e).lower()
        return "credit balance" in detail      # out of credit comes back as 400
    return True


def why(e):
    code = getattr(e, "status_code", None)
    detail = str(getattr(e, "message", "") or e).lower()
    if "credit balance" in detail:
        return "Claude's credits ran out"
    if code == 401:
        return "Claude's key was refused"
    if code == 429:
        return "Claude was rate-limited"
    if code and code >= 500:
        return "Claude's servers were busy"
    return "Claude couldn't answer"


def _hist(messages):
    """Paul's chat (text only) in alternating turns, newest HISTORY_TURNS."""
    out = []
    for m in messages[-HISTORY_TURNS:]:
        role = "user" if m.get("role") == "user" else "assistant"
        text = (m.get("text") or "").strip()
        if not text:
            continue
        if out and out[-1][0] == role:
            out[-1] = (role, out[-1][1] + "\n\n" + text)
        else:
            out.append((role, text))
    while out and out[0][0] != "user":
        out.pop(0)
    return out


# ---- Gemini ----------------------------------------------------------------
def ask_gemini(client, genai, system, messages, files, text):
    contents = [genai.types.Content(role="user" if r == "user" else "model",
                                    parts=[genai.types.Part.from_text(text=t)])
                for r, t in _hist(messages)]
    parts = []
    for f in files or []:
        if f["mime"].startswith("image/") or f["mime"] == "application/pdf":
            parts.append(genai.types.Part.from_bytes(data=f["data"], mime_type=f["mime"]))
        else:
            parts.append(genai.types.Part.from_text(
                text=f"File {f['name']}:\n" + f["data"].decode("utf-8", "replace")))
    parts.append(genai.types.Part.from_text(text=text or "(see attached)"))
    contents.append(genai.types.Content(role="user", parts=parts))
    last = None
    for model in GEMINI_MODELS:
        try:
            r = client.models.generate_content(
                model=model, contents=contents,
                config=genai.types.GenerateContentConfig(system_instruction=system + BACKUP_NOTE))
            if r.text and r.text.strip():
                return r.text.strip(), model
        except Exception as e:      # this model's daily limit, retired, etc. — try the next
            last = e
    raise last or RuntimeError("Gemini gave no answer")


# ---- OpenAI (plain HTTPS, no extra package) ----------------------------------
def _openai_parts(files, text):
    parts = []
    for f in files or []:
        b64 = base64.b64encode(f["data"]).decode("ascii")
        if f["mime"].startswith("image/"):
            parts.append({"type": "image_url", "image_url": {"url": f"data:{f['mime']};base64,{b64}"}})
        elif f["mime"] == "application/pdf":
            parts.append({"type": "file", "file": {"filename": f["name"],
                                                   "file_data": f"data:application/pdf;base64,{b64}"}})
        else:
            parts.append({"type": "text", "text": f"File {f['name']}:\n" + f["data"].decode("utf-8", "replace")})
    parts.append({"type": "text", "text": text or "(see attached)"})
    return parts


def ask_openai(key, system, messages, files, text, model=None, timeout=120):
    msgs = [{"role": "system", "content": system + BACKUP_NOTE}]
    msgs += [{"role": r, "content": t} for r, t in _hist(messages)]
    msgs.append({"role": "user", "content": _openai_parts(files, text)})
    last = None
    for m in ([model] if model else []) + [x for x in OPENAI_MODELS if x != model]:
        req = urllib.request.Request(
            "https://api.openai.com/v1/chat/completions", method="POST",
            data=json.dumps({"model": m, "messages": msgs}).encode(),
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.loads(r.read())
            answer = (d["choices"][0]["message"].get("content") or "").strip()
            if answer:
                return answer, m
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:300]
            last = RuntimeError(f"OpenAI said {e.code}: {body}")
            if e.code in (401, 429) or "insufficient_quota" in body:
                break                     # key or money problem: other models won't help
        except Exception as e:
            last = e
    raise last or RuntimeError("OpenAI gave no answer")


def answer_with_backups(reason, backups, system, messages, files, text):
    """backups = [(label, callable(system, messages, files, text) -> (answer, model))].
    Returns (answer with a who-answered note, log of failures) or raises if all fail."""
    tried = []
    for label, call in backups:
        try:
            answer, model = call(system, messages, files, text)
            note = f"\n\n_↪ Answered by backup brain {label} ({model}) — {reason}._"
            return answer + note, tried
        except Exception as e:
            tried.append(f"{label}: {str(e)[:120]}")
    raise RuntimeError(f"{reason}, and the backup brains failed too — " + "; ".join(tried))


def selftest():
    class E(Exception):
        def __init__(self, code, msg=""):
            self.status_code, self.message = code, msg
    assert should_fall_back(E(529)) and should_fall_back(E(401)) and should_fall_back(E(None))
    assert not should_fall_back(E(400, "prompt is too long"))
    assert should_fall_back(E(400, "Your credit balance is too low"))
    h = _hist([{"role": "assistant", "text": "hi"}, {"role": "user", "text": "a"},
               {"role": "user", "text": "b"}, {"role": "assistant", "text": "c"}])
    assert h == [("user", "a\n\nb"), ("assistant", "c")], h

    def bad(*a):
        raise RuntimeError("down")
    ans, tried = answer_with_backups("Claude was busy", [("Gemini", bad), ("OpenAI", lambda *a: ("ok", "gpt-x"))],
                                     "sys", [], [], "q")
    assert ans.startswith("ok") and "OpenAI (gpt-x)" in ans and tried
    try:
        answer_with_backups("x", [("Gemini", bad)], "s", [], [], "q")
        raise AssertionError("should fail")
    except RuntimeError as e:
        assert "backup brains failed" in str(e)
    p = _openai_parts([{"name": "a.pdf", "mime": "application/pdf", "data": b"%PDF"}], "read")
    assert p[0]["type"] == "file" and p[-1]["text"] == "read"
    return "troy_backup: 6/6 passed"


if __name__ == "__main__":
    print(selftest())
