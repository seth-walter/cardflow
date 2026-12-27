import os
import tempfile
import threading
import time
from pathlib import Path

# The project's .env, wherever the app was launched from.
ENV_PATH = str(Path(__file__).resolve().parents[1] / ".env")

_write_lock = threading.Lock()


def save_env_value(key: str, value: str, env_path: str = ENV_PATH) -> None:
    """Set one value in .env, leaving every other line alone.

    Parallel eBay calls refresh an expired token at the same moment and all land here.
    Writing the file in place let them overwrite each other's tails, so one thread writes
    at a time and the finished file is swapped in whole: a reader never sees half of it.
    """
    with _write_lock:
        lines = []
        if os.path.exists(env_path):
            with open(env_path, "r", encoding="utf-8") as f:
                lines = f.readlines()

        new_lines, found = [], False
        for line in lines:
            if line.startswith(f"{key}="):
                new_lines.append(f"{key}={value}\n")
                found = True
            else:
                new_lines.append(line)
        if not found:
            if new_lines and not new_lines[-1].endswith("\n"):
                new_lines[-1] += "\n"
            new_lines.append(f"{key}={value}\n")

        # Named .env.*, which .gitignore covers: it holds the same secrets.
        handle, temp_path = tempfile.mkstemp(
            prefix=".env.", suffix=".tmp", dir=os.path.dirname(os.path.abspath(env_path)))
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as f:
                f.writelines(new_lines)
            for attempt in range(10):
                try:
                    os.replace(temp_path, env_path)
                    break
                except PermissionError:
                    # Windows refuses while OneDrive or another process has .env open.
                    if attempt == 9:
                        raise
                    time.sleep(0.1)
        finally:
            if os.path.exists(temp_path):
                os.remove(temp_path)
