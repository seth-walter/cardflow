"""Saving to .env must never damage the other lines, even with many savers at once.

Run: python tools/test_env_utils.py
"""

import os
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from utils.env_utils import save_env_value

failures = []


def check(name, ok, detail=""):
    print("  {}  {}{}".format("ok  " if ok else "FAIL", name, "" if ok else " -> {}".format(detail)))
    if not ok:
        failures.append(name)


folder = tempfile.mkdtemp()
path = os.path.join(folder, ".env")
with open(path, "w", encoding="utf-8") as f:
    f.write("A=1\n# note\nTOKEN=old\nLAST_KEY=keep-me")

save_env_value("NEW", "x", path)
text = open(path, encoding="utf-8").read()
check("a new key gets its own line", text.endswith("LAST_KEY=keep-me\nNEW=x\n"), text)

with ThreadPoolExecutor(12) as pool:
    list(pool.map(lambda n: save_env_value("TOKEN", "t" * (n * 37 % 900 + 1), path), range(60)))
lines = open(path, encoding="utf-8").read().split("\n")
check("60 savers at once leave every line intact",
      len(lines) == 6 and lines[:2] == ["A=1", "# note"] and lines[2].startswith("TOKEN=t")
      and lines[3:] == ["LAST_KEY=keep-me", "NEW=x", ""], lines)
check("no temp files left behind", os.listdir(folder) == [".env"], os.listdir(folder))

print("\n" + ("ALL CHECKS PASSED" if not failures else "FAILED: " + ", ".join(failures)))
sys.exit(1 if failures else 0)
