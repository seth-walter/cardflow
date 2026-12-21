"""Build today's markdown plan and save it to data/markdown_plan.json.

Read-only on eBay: it loads your live listings and searches current listings of the
same cards, then writes the plan. Nothing changes until you press Approve on the
Markdowns page. Run daily by the "CardFlow Markdowns" scheduled task:

    venv\\Scripts\\python.exe tools\\build_markdowns.py
"""

import os
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(str(ROOT))

from services import markdown_service  # noqa: E402

LOG_FILE = ROOT / "data" / "build_markdowns.log"


def log(message: str) -> None:
    line = "{} {}".format(datetime.now().strftime("%Y-%m-%d %H:%M:%S"), message)
    print(line, flush=True)
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(str(LOG_FILE), "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def main() -> int:
    started = time.time()
    try:
        plan = markdown_service.build(on_progress=log)
    except Exception:
        log("FAILED:\n" + traceback.format_exc())
        return 1
    markdown_service.save_plan(plan)
    rows = plan["rows"]
    log("Plan saved: {} markdown(s), {} ticked, ${:,.2f} total cut (${:,.2f} ticked) "
        "from {} card listing(s), {} sitting. {:.0f}s.".format(
            len(rows), sum(1 for r in rows if r["ticked"]), plan["total_cut"],
            plan["ticked_cut"], plan["card_listings"], plan["candidates"],
            time.time() - started))
    return 0


if __name__ == "__main__":
    sys.exit(main())
