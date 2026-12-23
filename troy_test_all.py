"""Runs EVERY Troy test in one go —  python troy_test_all.py

GitHub runs this by itself on every change (.github/workflows/test-troy.yml).
Uses no API keys, costs nothing, and never touches the real D: or H: drives.
Prints PASS or FAIL for each part. The last line says if Troy is safe to use.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = ["troy_doctor.py", "troy_excel_selftest.py", "troy_backup.py", "troy_files.py",
           "troy_gif.py", "troy_knowledge.py", "troy_web.py", "troy_builder.py", "troy_fixes_selftest.py"]

# Opens Troy's real page with no browser and checks that nothing crashes.
OPEN_TROY = """
from streamlit.testing.v1 import AppTest
at = AppTest.from_file("app.py", default_timeout=120).run()
bad = [e.value for e in at.exception]
print("Troy's page crashed: " + str(bad) if bad else "Troy's page opened")
raise SystemExit(1 if bad or not at.button else 0)
"""

# Things that look like real keys. Short made-up ones in the tests don't count.
KEYS = re.compile(r"sk-ant-[\w-]{30,}|sk-proj-[\w-]{30,}|AIza[\w-]{30,}|gh[pousr]_\w{30,}|github_pat_\w{30,}")


def run(args):
    env = {k: v for k, v in os.environ.items()
           if not k.endswith("_API_KEY") and k not in ("GITHUB_TOKEN", "TROY_MEMORY_REPO")}
    env["PYTHONIOENCODING"] = "utf-8"
    if "-c" in args:       # opening the page on the laptop must not use the real D: or H:
        env["TROY_DRIVE"] = env["TROY_DRIVE_BACKUP"] = str(HERE / "no-drive-in-tests")
    try:
        p = subprocess.run([sys.executable, *args], cwd=HERE, env=env, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=300)
    except subprocess.TimeoutExpired:
        return False, "took longer than 5 minutes"
    out = (p.stdout + "\n" + p.stderr).strip()
    # Some self-tests print FAILED but still exit normally, so read the words too.
    good = p.returncode == 0 and not re.search(r"^FAIL |: FAILED", out, re.M)
    return good, out


def leaked_keys():
    files = subprocess.run(["git", "ls-files"], cwd=HERE, capture_output=True, text=True).stdout.splitlines()
    return [f for f in files if (HERE / f).is_file()
            and KEYS.search((HERE / f).read_text(encoding="utf-8", errors="ignore"))]


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # Windows can't print → or emoji
    results = []

    def report(name, good, out=""):
        results.append(good)
        print(("PASS " if good else "FAIL ") + name, flush=True)
        if not good:
            lines = [ln for ln in out.splitlines() if ln.startswith("FAIL")] or out.splitlines()[-25:]
            print("\n".join("     " + ln for ln in lines), flush=True)

    for script in SCRIPTS:
        report(script, *run([script]))
    report("Troy's page opens", *run(["-c", OPEN_TROY]))
    found = leaked_keys()
    report("No API keys in the code", not found, "Looks like a key in: " + ", ".join(found))

    bad = results.count(False)
    print(f"\n{len(results) - bad} of {len(results)} passed — "
          + ("SAFE TO USE" if not bad else "DO NOT USE THIS VERSION"))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
