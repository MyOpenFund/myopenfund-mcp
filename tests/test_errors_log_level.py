"""'Call again' tool errors are logged by FastMCP at INFO, the others at ERROR (TASK-8)."""

import logging

from myopenfund_mcp.companies.common import WarmingError
from myopenfund_mcp.errors import INDEX_NOT_READY, NOT_FOUND, WARMING, tool_error


def test_retry_later_codes_log_at_info():
    assert tool_error(INDEX_NOT_READY, "x").log_level == logging.INFO
    assert tool_error(WARMING, "x").log_level == logging.INFO
    assert WarmingError(1, 3).log_level == logging.INFO


def test_other_codes_log_at_error():
    assert tool_error(NOT_FOUND, "x").log_level == logging.ERROR
