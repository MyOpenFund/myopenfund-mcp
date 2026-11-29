"""The skill-vs-no-skill scenarios. Each scenario module defines its `Scenario` and a `scripted` good model
(an async function over a `RecordingClient`); register both here, by scenario name."""

from . import capex
from .base import Call, RecordingClient, Scenario, Script, Verdict, close_server, make_server, run_scripted

SCENARIOS: dict[str, Scenario] = {s.name: s for s in (capex.CAPEX_SCENARIO,)}
SCRIPTED: dict[str, Script] = {"capex": capex.scripted}

__all__ = ["SCENARIOS", "SCRIPTED", "Call", "RecordingClient", "Scenario", "Script", "Verdict", "close_server",
           "make_server", "run_scripted"]
