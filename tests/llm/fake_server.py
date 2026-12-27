"""A scenario's fake server over stdio, for the Claude Code runner (`claude_runner.run_claude`).

    python tests/llm/fake_server.py --scenario NAME --skills on|off

Serves `make_server(SCENARIOS[NAME], skills=..., tmp_path=<a fresh temp dir>)` (the real server over the
scenario's fake SEC, offline) on stdin/stdout, and closes it on exit. It runs as a plain script, outside
pytest, so it puts `tests/` and `tests/llm/` on `sys.path` itself (the scenario modules import sibling test
modules). stdout carries the MCP protocol only: logs go to stderr. SIGTERM (Claude Code stopping its MCP
servers) closes the indexer, removes the temp dir and exits 0 (without waiting on the stdin reader thread).
"""
from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
for path in (HERE.parent, HERE):  # tests/ (test_filings_indexer, fakes), tests/llm/ (scenarios, checks)
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))


#: a provider's keys, whose presence would let a tool ask it for prices
PROVIDER_KEYS = ("TIINGO_API_KEY", "MASSIVE_API_KEY", "FRED_API_KEY")


def go_offline() -> None:
    """No request may leave this process, whatever a scenario lets a tool do: the keys go, and a connection to
    anything but this machine is refused."""
    import socket

    for name in PROVIDER_KEYS:
        os.environ.pop(name, None)
    real = socket.socket.connect

    def connect(self, address):
        if self.family != getattr(socket, "AF_UNIX", None) and address[0] not in ("127.0.0.1", "::1", "localhost"):
            raise OSError("a bench server is offline")
        return real(self, address)

    socket.socket.connect = connect
    socket.getaddrinfo = _refuse


def _refuse(*_args, **_kwargs):
    raise OSError("a bench server is offline")


def main(argv: list[str] | None = None) -> int:
    from scenarios import IDEA_SCENARIOS, QUESTION_SCENARIOS, SCENARIOS, close_server, make_server

    known = {**SCENARIOS, **IDEA_SCENARIOS, **QUESTION_SCENARIOS}

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scenario", required=True, choices=sorted(known))
    parser.add_argument("--skills", required=True, choices=("on", "off"))
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s")
    go_offline()
    terminated = False

    def on_sigterm(*_):
        nonlocal terminated
        terminated = True
        raise SystemExit(0)  # runs the finally and the temp dir cleanup below

    signal.signal(signal.SIGTERM, on_sigterm)
    try:
        with tempfile.TemporaryDirectory(prefix="myopenfund-") as tmp:
            server = make_server(known[args.scenario], skills=args.skills == "on", tmp_path=Path(tmp))
            try:
                server.run(transport="stdio", show_banner=False)
            finally:
                close_server(server)
    except SystemExit:
        if not terminated:
            raise
        # Cleaned up. The stdio transport's stdin reader thread would block a normal interpreter exit.
        sys.stderr.flush()
        os._exit(0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
