"""Local control panel: queue test runs and build the Daily QA Report from a browser.

    uv run python scripts/control_panel.py              # then open http://127.0.0.1:8765
    uv run python scripts/control_panel.py --port 9000

It starts processes on this machine and has no login, so it only listens on 127.0.0.1 and rejects
requests whose Host isn't localhost (DNS rebinding) or that lack the panel's own header (cross-site posts).
Jobs are a fixed menu of the repo's own commands — nothing the browser sends is run as a command.

Jobs run one at a time: every pytest run wipes allure-results/ (--clean-alluredir), which the chat
collector reads, and the deliverable collector consumes the manifest the generation run writes.
Logs go to logs/control-panel/<job id>.log and the job list to logs/control-panel/jobs.json.

A job can run on another account than the env file's (the Account fields): its email is saved with the job, its
password is only held in memory until the job ends and handed to the steps as TEST_USER_*_OVERRIDE (see config).

The code lives in utils/control_panel/; the page is scripts/control_panel.html.
"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from utils.control_panel.server import serve

DEFAULT_PORT = 8765


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args()

    if not serve(args.port):
        return 0
    # re-exec in place (same interpreter, port and arguments) so code edits take effect; the listening socket is
    # closed by now and isn't inheritable, so the new process binds the port again
    print("Restarting the control panel to pick up code changes…", flush=True)
    try:
        os.execv(sys.executable, [sys.executable, str(Path(__file__).resolve()), *sys.argv[1:]])
    except OSError as e:
        print(f"Restart failed ({e}) — start the panel again by hand.", file=sys.stderr)
        return 1
    return 0  # unreachable: execv only returns by raising


if __name__ == "__main__":
    sys.exit(main())
