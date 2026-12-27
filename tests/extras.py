"""Which optional extras this test run has: toolsets mounted by installation alone change exact tool lists."""
import importlib.util

#: market_prices and market_etfs are mounted whenever the [market] extra is installed (they need no setting)
MARKET_INSTALLED = importlib.util.find_spec("market_data") is not None
MARKET_TOOLS = {"market_prices", "market_etfs"} if MARKET_INSTALLED else set()
MARKET_STATUS = "enabled" if MARKET_INSTALLED else "not installed"
