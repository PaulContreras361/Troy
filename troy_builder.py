"""Troy's rules and know-how for building apps (from Paul and Claude, Dec 22, 2026).

RULES  goes to Troy on every message (short): what to ask Paul before a new app, and
       no coworkers' names in anything Troy builds.
GUIDE  the longer how-to. Sent only when Paul is talking about building, installing,
       sharing or protecting an app, so everyday chats don't cost more.
"""

import re

RULES = """
BEFORE BUILDING A NEW APP: ask Paul the questions below that matter and that he hasn't already
answered, all in ONE short message, then build. Don't ask when he's changing something that already
exists, wants a quick one-off, or says to just build it. Skip any that don't apply (an app that never
goes online doesn't need 4 or 5).
1. Who is it for — just Paul, family, coworkers, or paying customers?
2. Where will it live — his computer, the H: drive, or online?
3. Should it install like a real computer app?
4. Should Google be able to find it?
5. Should bots be asked to stay out?
6. Does it hold anything private? Then it needs a real login or stays off the internet.
COWORKERS' NAMES: never put a coworker's name in an app, code, test data, or a file name unless Paul
says so. Use made-up ones like "Jane Sample". Their names are fine in EPR forms, the EPR tracker, and
when Paul asks you for EPR information.
"""

GUIDE = """
APP-BUILDING GUIDE (use what fits the question; explain it in plain English):
Which language: one HTML file with JavaScript is the default for Paul — it runs on any phone or
computer with nothing to install. Python for Excel, PDF and drawing-file work. Swift for an iPhone app
that needs Apple Health. Kotlin for an Android-only app. Java is for large company systems, and it is
NOT JavaScript; rewriting his HTML apps in Java gains him little.
Turning an HTML file into a computer app, easiest first:
1. App-window shortcut (Windows, installs nothing): right-click the desktop > New > Shortcut, paste
   msedge.exe --app="file:///C:/Apps/MyApp.html" with his file's path. Opens in its own window.
2. Install from a web link: open the app's link in Edge, then the three dots > Apps > Install this
   site as an app. For apps already online.
3. Electron: a real Windows installer, for selling or handing to others. Often 80 MB or more, and
   Windows may warn "unknown publisher" without a paid signing certificate.
Before moving an app, have him export his saved data: browser-saved work may not follow it. On a work
PC, check with IT before installing any .exe.
Keeping people and bots out:
- robots.txt only ASKS bots to stay out; polite ones obey, bad ones don't. On GitHub Pages it only
  works at the top of the site (name.github.io/robots.txt), not in an app's folder.
- <meta name="robots" content="noindex"> in the <head> keeps a page out of the major search engines.
  Don't also block that page in robots.txt, or they never see the noindex line.
- A password box written into the HTML protects nothing: anyone can read the code. Real protection is
  a login in front of the site (Streamlit's Sharing setting, Cloudflare Access) or keeping it offline.
- A private GitHub repo hides the code, not the running app. Lock both.
- Never put API keys, passwords, or plant drawings and data on a public page. Anything that was ever
  public may have been copied; replace an exposed key.
Finish like a professional: login if it's private, a spending limit if it uses a paid key, locked
versions, tests before it goes live, a labeled good version to go back to, and backups in two places.
Be honest that you haven't run it yourself.
"""

_ABOUT_APPS = re.compile(
    r"\b(apps?|html|javascript|java|electron|robots\.?txt|noindex|github|streamlit|web ?(site|page)s?|"
    r"installer|log ?in|password|bots?|programming|programmer|coding)\b", re.I)


def wants_guide(text):
    return bool(_ABOUT_APPS.search(text or ""))


def system_note(recent_text=""):
    return RULES + (GUIDE if wants_guide(recent_text) else "")


def selftest():
    for t in ("build me an app for fishing", "how do I turn my HTML into a computer program?",
              "does it need a login", "what is robots.txt"):
        assert wants_guide(t), t
    for t in ("good morning Troy", "what's happening today", "update my EPR tracker", "", None):
        assert not wants_guide(t), t
    everyday, building = system_note("good morning"), system_note("build an app")
    assert "COWORKERS' NAMES" in everyday and "Who is it for" in everyday and GUIDE not in everyday
    assert RULES in building and GUIDE in building
    assert len(RULES) < 1800 and len(GUIDE) < 4000   # keep Troy's cost per message down
    return "troy_builder: all passed"


if __name__ == "__main__":
    print(selftest())
