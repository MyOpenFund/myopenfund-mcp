"""The skill-vs-no-skill scenarios. Each scenario module defines its `Scenario` and a `scripted` good model
(an async function over a `RecordingClient`); register both here, by scenario name."""

from . import ambiguous_quarter, backtest_panel, capex, earnings_update, fact_check, tear_sheet
from .base import Call, RecordingClient, Scenario, Script, Verdict, close_server, make_server, run_scripted
from .idea import IDEA_SCENARIOS, IDEA_SCRIPTED, QUESTION_SCENARIOS, QUESTION_SCRIPTED

SCENARIOS: dict[str, Scenario] = {s.name: s for s in (capex.CAPEX_SCENARIO, tear_sheet.TEAR_SHEET_SCENARIO,
                                                  earnings_update.EARNINGS_UPDATE_SCENARIO,
                                                  backtest_panel.BACKTEST_PANEL_SCENARIO,
                                                  backtest_panel.BACKTEST_LARGE_SCENARIO,
                                                  fact_check.FACT_CHECK_SCENARIO,
                                                  ambiguous_quarter.AMBIGUOUS_QUARTER_SCENARIO)}
SCRIPTED: dict[str, Script] = {"capex": capex.scripted, "tear_sheet": tear_sheet.scripted,
                             "earnings_update": earnings_update.scripted,
                             "backtest_panel": backtest_panel.scripted,
                             "backtest_panel_large": backtest_panel.scripted_large,
                             "fact_check": fact_check.scripted,
                             "ambiguous_quarter": ambiguous_quarter.scripted}

#: the conversations of test-an-idea, apart: they have their own bench and gate (idea_bench.py), so the gate of the
#: recipes above stays as it was
__all__ = ["IDEA_SCENARIOS", "IDEA_SCRIPTED", "QUESTION_SCENARIOS", "QUESTION_SCRIPTED", "SCENARIOS", "SCRIPTED", "Call", "RecordingClient", "Scenario", "Script", "Verdict", "close_server",
           "make_server", "run_scripted"]
