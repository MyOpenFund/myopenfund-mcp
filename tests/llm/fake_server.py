"""A scenario's fake server over stdio, for the Claude Code runner (`claude_runner.run_claude`).

    python tests/llm/fake_server.py --scenario NAME --skills on|off

Serves `make_server(SCENARIOS[NAME], skills=..., tmp_path=<a fresh temp dir>)` (the real server over the
scenario's fake SEC, offline) on stdin/stdout, and closes it on exit. It runs as a plain script, outside
pytest, so it puts `tests/` and `tests/llm/` on `sys.path` itself (the scenario modules import sibling test
modules). stdout carries the MCP protocol only: logs go to stderr. SIGTERM (Claude Code stopping its MCP
servers) exits cleanly, so the indexer is closed and the temp dir removed.
"""
from __future__ import annotations

import argparse
import logging
import signal
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
for path in (HERE.parent, HERE):  # tests/ (test_filings_indexer, fakes), tests/llm/ (scenarios, checks)
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))


def main(argv: list[str] | None = None) -> int:
    from scenarios import SCENARIOS, close_server, make_server

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scenario", required=True, choices=sorted(SCENARIOS))
    parser.add_argument("--skills", required=True, choices=("on", "off"))
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # SystemExit runs the finally and the cleanup below
    with tempfile.TemporaryDirectory(prefix="mof-fake-server-") as tmp:
        server = make_server(SCENARIOS[args.scenario], skills=args.skills == "on", tmp_path=Path(tmp))
        try:
            server.run(transport="stdio", show_banner=False)
        finally:
            close_server(server)
    return 0


if __name__ == "__main__":
    sys.exit(main())
