"""Which optional extras this test run has: toolsets mounted by installation alone change exact tool lists."""
import importlib.util

#: market_prices and market_etfs are mounted whenever the [market] extra is installed (they need no setting)
MARKET_INSTALLED = importlib.util.find_spec("market_data") is not None
MARKET_TOOLS = {"market_prices", "market_etfs"} if MARKET_INSTALLED else set()
MARKET_STATUS = "enabled" if MARKET_INSTALLED else "not installed"

#: the macro tools: same rule, the [macro] extra
MACRO_INSTALLED = importlib.util.find_spec("macro_data") is not None
MACRO_TOOLS = {"macro_catalog", "macro_series", "macro_calendar", "macro_surprises"} if MACRO_INSTALLED else set()
MACRO_STATUS = "enabled" if MACRO_INSTALLED else "not installed"

#: the backtest tools are mounted whenever the [backtest] extra is installed (they need no setting)
BACKTEST_INSTALLED = importlib.util.find_spec("quant_lab") is not None
BACKTEST_TOOLS = ({"backtest_prepare", "backtest_run", "backtest_status", "backtest_report"} if BACKTEST_INSTALLED
                  else set())
BACKTEST_TEMPLATES = ["backtest://{run_id}/report.html"] if BACKTEST_INSTALLED else []
BACKTEST_STATUS = "enabled" if BACKTEST_INSTALLED else "not installed"
