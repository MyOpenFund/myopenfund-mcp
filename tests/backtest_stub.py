"""Stands for ``python -m quant_lab.cli``: writes the files a run writes, and behaves as the sheet's first line
asks. Every process it starts writes its number in ``pids/`` of the run directory's parent."""
import json
import os
import sys
import time
from pathlib import Path


def pid(name):
    folder = Path("pids")  # the working folder is the run's own
    folder.mkdir(exist_ok=True)
    (folder / name).write_text(str(os.getpid()))


def main():
    args = sys.argv[1:]
    sheet, out = Path(args[2]), Path(args[args.index("--out") + 1])
    mode = sheet.read_text().splitlines()[0].removeprefix("# ")
    pid("leader")
    Path("seen.json").write_text(json.dumps({"args": args, "env": dict(os.environ), "path": sys.path,
                                             "stdin": sys.stdin.read(), "session": os.getsid(0) == os.getpid()}))
    print("printed by the run")
    if mode == "dies-first":
        sys.exit(3)

    def status(state, error=None):
        out.mkdir(exist_ok=True)
        (out / "new").write_text(json.dumps({"state": state, "phase": "decisions", "done": 1, "total": 4,
                                             "error": error}))
        os.replace(out / "new", out / "status.json")

    status("running")
    if mode in ("workers", "leaves-worker"):
        if os.fork() == 0:
            pid("worker")
            time.sleep(120)
            os._exit(0)
        while not Path("pids/worker").exists():
            time.sleep(0.01)
    if mode in ("hangs", "workers"):
        time.sleep(120)
    if mode == "waits":
        while not (sheet.parent.parent.parent.parent / "go").exists():
            time.sleep(0.02)
    if mode == "crashes":
        os.kill(os.getpid(), 9)
    if mode == "fails":
        status("failed", "[no_prices] nothing to read")
        sys.exit(1)
    status("completed")
    if mode == "completed-then-hangs":
        time.sleep(120)


main()
