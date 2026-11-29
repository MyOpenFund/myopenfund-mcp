"""The skill-vs-no-skill scenarios. Each scenario module defines its `Scenario` and a `scripted` good model
(an async function over a `RecordingClient`); register both here, by scenario name."""

from . import capex, earnings_update, tear_sheet
from .base import Call, RecordingClient, Scenario, Script, Verdict, close_server, make_server, run_scripted

SCENARIOS: dict[str, Scenario] = {s.name: s for s in (capex.CAPEX_SCENARIO, tear_sheet.TEAR_SHEET_SCENARIO,
                                                  earnings_update.EARNINGS_UPDATE_SCENARIO)}
SCRIPTED: dict[str, Script] = {"capex": capex.scripted, "tear_sheet": tear_sheet.scripted,
                             "earnings_update": earnings_update.scripted}

__all__ = ["SCENARIOS", "SCRIPTED", "Call", "RecordingClient", "Scenario", "Script", "Verdict", "close_server",
           "make_server", "run_scripted"]
