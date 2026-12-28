"""Every environment variable the server reads is documented for operators."""
import re
from pathlib import Path

import pytest

from myopenfund_mcp.config import REMOVED_MARKET_VARIABLES

ROOT = Path(__file__).resolve().parent.parent
# The variables config.py names, less the removed ones it names only to warn that they are ignored.
SERVER_VARS = sorted(set(re.findall(r'"(MOF_[A-Z0-9_]+)"', (ROOT / "src/myopenfund_mcp/config.py").read_text()))
                     - set(REMOVED_MARKET_VARIABLES))


def test_config_reads_variables():
    assert "MOF_MCP_TRANSPORT" in SERVER_VARS and "MOF_VAULT_DATABASE_URL" in SERVER_VARS


@pytest.mark.parametrize("doc", [".env.example", "README.md"])
def test_every_server_variable_is_documented(doc):
    text = (ROOT / doc).read_text()
    # whole names: MOF_CACHE must not be satisfied by a mention of MOF_CACHE_DIR
    mentioned = set(re.findall(r"\bMOF_[A-Z0-9_]+\b", text))
    missing = [name for name in SERVER_VARS if name not in mentioned]
    assert missing == []


def test_readme_has_the_no_infrastructure_section():
    text = (ROOT / "README.md").read_text()
    heading = "## Try it at home, without any infrastructure"
    assert text.count(heading) == 1
    assert text.count("## Contents") == 1
    section = text.split(heading, 1)[1].split("\n## Quick start", 1)[0]
    for needle in ("MOF_SEC_CONTACT", "mcpServers", "myopenfund-mcp warm", "MOF_CACHE=off", "1.1 GB",
                   "uvx --from", "companies_search_filings", "companies_filings"):
        assert needle in section, needle


SKILL_NAMES = ("company-figures", "point-in-time", "raw-xbrl-facts", "filing-text", "company-tear-sheet",
               "earnings-update", "backtest-panel", "fact-check", "test-an-idea")


def test_readme_has_the_skills_section():
    text = (ROOT / "README.md").read_text()
    assert text.count("\n## Skills\n") == 1
    section = text.split("\n## Skills\n", 1)[1].split("\n## ", 1)[0]
    for needle in (*SKILL_NAMES, "MOF_SKILLS_ENABLED", "2.1.331", "1.147", "src/myopenfund_mcp/skills/",
                   ".claude/skills/"):
        assert needle in section, needle


ENV_EXAMPLE = (ROOT / ".env.example").read_text()
DEPLOYMENT_ONLY = {"MOF_MCP_BIND_ADDR", "MOF_MCP_BIND_PORT", "MOF_VAULT_DOCKER_NETWORK"}
# Settings field for each server variable, to compare the documented default.
FIELDS = {
    "MOF_MCP_TRANSPORT": "transport", "MOF_MCP_HOST": "host", "MOF_MCP_PORT": "port",
    "MOF_MCP_PATH": "path", "MOF_MCP_TOKENS": "tokens", "MOF_VAULT_DATABASE_URL": "vault_database_url",
    "MOF_MCP_QUERY_TIMEOUT_S": "query_timeout_s", "MOF_MCP_CONNECT_TIMEOUT_S": "connect_timeout_s",
    "MOF_MCP_DEFAULT_ROWS": "default_rows", "MOF_MCP_MAX_ROWS": "max_rows",
    "MOF_MCP_MAX_RESULT_CHARS": "max_result_chars", "MOF_MCP_MAX_ERROR_SAMPLES": "max_error_samples",
    "MOF_MCP_MAX_TEXT_CHARS": "max_text_chars",
    "MOF_COMPANIES_CATALOG": "companies_catalog", "MOF_COMPANIES_DATA_ROOT": "companies_data_root",
    "MOF_COMPANIES_QUERY_TIMEOUT_S": "companies_query_timeout_s",
    "MOF_COMPANIES_MAX_COMPANIES": "companies_max_companies",
    "MOF_COMPANIES_MAX_CONCURRENCY": "companies_max_concurrency",
    "MOF_COMPANIES_Q4_RULE": "companies_q4_rule",
    "MOF_RAG_QDRANT_HOST": "rag_qdrant_host", "MOF_RAG_QDRANT_PORT": "rag_qdrant_port",
    "MOF_RAG_QDRANT_API_KEY": "rag_qdrant_api_key", "MOF_RAG_QDRANT_HTTPS": "rag_qdrant_https",
    "MOF_RAG_QDRANT_TIMEOUT": "rag_qdrant_timeout", "MOF_RAG_COLLECTION": "rag_collection",
    "MOF_RAG_MODEL_CACHE": "rag_model_cache", "MOF_RAG_ONNX_THREADS": "rag_onnx_threads",
    "MOF_RAG_DEFAULT_LIMIT": "rag_default_limit", "MOF_RAG_MAX_LIMIT": "rag_max_limit",
    "MOF_RAG_CODES_TTL_S": "rag_codes_ttl_s", "MOF_RAG_CODES_RETRY_S": "rag_codes_retry_s",
    "MOF_RAG_CALL_TIMEOUT_S": "rag_call_timeout_s", "MOF_RAG_MAX_CONCURRENCY": "rag_max_concurrency",
    "MOF_RAG_CHECK_RETRY_S": "rag_check_retry_s", "MOF_RAG_DESCRIPTION_NOTES": "rag_description_notes",
    "MOF_RAG_DATE_FILTER_MODE": "rag_date_filter_mode", "MOF_RAG_DATE_FILTER_REFRESH_S": "rag_date_filter_refresh_s",
    "MOF_RAG_DATE_FILTER_RETRY_S": "rag_date_filter_retry_s",
    "MOF_SEC_CONTACT": "sec_contact", "MOF_SEC_MAX_RPS": "sec_max_rps", "MOF_SEC_TIMEOUT_S": "sec_timeout_s",
    "MOF_SEC_RETRIES": "sec_retries", "MOF_SEC_CALL_BUDGET_S": "sec_call_budget_s",
    "MOF_SEC_POSITIONS_LOOKBACK_Y": "sec_positions_lookback_y", "MOF_SEC_MEMO_COMPANIES": "sec_memo_companies",
    "MOF_SEC_FAILURE_TTL_S": "sec_failure_ttl_s", "MOF_SEC_POSITIONS_DONOR_DEPTH": "sec_positions_donor_depth",
    "MOF_SEC_TTM_LOOKBACK_M": "sec_ttm_lookback_m", "MOF_SEC_FRESHNESS_BUDGET_S": "sec_freshness_budget_s",
    "MOF_COMPANIES_SOURCE": "companies_source", "MOF_CACHE": "cache", "MOF_CACHE_DIR": "cache_dir",
    "MOF_CACHE_MAX_GB": "cache_max_gb", "MOF_CACHE_EVICT_TO": "cache_evict_to",
    "MOF_CACHE_TMP_GRACE_S": "cache_tmp_grace_s", "MOF_CACHE_TTL_SUBMISSIONS_H": "cache_ttl_submissions_h",
    "MOF_CACHE_TTL_COMPANYFACTS_H": "cache_ttl_companyfacts_h", "MOF_FILINGS_MAX_DOCS": "filings_max_docs",
    "MOF_SKILLS_ENABLED": "skills_enabled",
    "MOF_FILINGS_SEARCH_DEFAULT_LIMIT": "filings_search_default_limit",
    "MOF_FILINGS_SEARCH_MAX_LIMIT": "filings_search_max_limit",
    "MOF_FILINGS_SEARCH_MAX_DOCS": "filings_search_max_docs",
    "MOF_FILINGS_READ_MAX_CHARS": "filings_read_max_chars",
    "MOF_FILINGS_NOT_READY_LISTED": "filings_not_ready_listed",
    "MOF_INDEX_WORKERS": "index_workers", "MOF_INDEX_CLOSE_TIMEOUT_S": "index_close_timeout_s",
    "MOF_INDEX_BATCH_SIZE": "index_batch_size", "MOF_INDEX_FIRST_BATCHES": "index_first_batches",
    "MOF_INDEX_FETCH_AHEAD": "index_fetch_ahead",
    "MOF_WARM_POLL_INTERVAL_S": "warm_poll_interval_s", "MOF_WARM_STALL_S": "warm_stall_s", "MOF_RAG_ONNX_PROVIDER": "rag_onnx_provider",
    "MOF_SEARCH_RRF_K": "search_rrf_k", "MOF_SEARCH_CANDIDATES": "search_candidates",
    "MOF_SEARCH_EIGENMIND": "search_eigenmind", "MOF_FILINGS_DEFAULT_FORMS": "filings_default_forms",
    "MOF_CHUNK_MAX_TOKENS": "chunk_max_tokens", "MOF_CHUNK_OVERLAP_TOKENS": "chunk_overlap_tokens",
    "MOF_MARKET_SOURCE": "market_source",
    "MOF_MARKET_MAX_INSTRUMENTS": "market_max_instruments", "MOF_MARKET_MAX_ROWS": "market_max_rows",
    "MOF_MARKET_LIVE_TIMEOUT_S": "market_live_timeout_s", "MOF_MARKET_LIVE_CONCURRENCY": "market_live_concurrency",
    "MOF_MACRO_SOURCE": "macro_source", "MOF_MACRO_DEFAULT_PERIODS": "macro_default_periods",
    "MOF_MACRO_MAX_ROWS": "macro_max_rows", "MOF_MACRO_LIVE_TIMEOUT_S": "macro_live_timeout_s",
    "MOF_MACRO_LIVE_CONCURRENCY": "macro_live_concurrency",
    "MOF_MARKET_PRECEDENCE": "market_precedence",
    "MOF_BACKTEST_DIR": "backtest_dir", "MOF_BACKTEST_DATA_DIR": "backtest_data_dir",
    "MOF_BACKTEST_CONCURRENCY": "backtest_concurrency", "MOF_BACKTEST_TIMEOUT_S": "backtest_timeout_s",
    "MOF_BACKTEST_LIVE_WARN": "backtest_live_warn", "MOF_BACKTEST_OPEN": "backtest_open",
    "MOF_BACKTEST_MAX_INSTRUMENTS": "backtest_max_instruments", "MOF_BACKTEST_READ_MAX_H": "backtest_read_max_h",
    "MOF_BACKTEST_LIVE_PER_DAY": "backtest_live_per_day", "MOF_BACKTEST_KEEP_DAYS": "backtest_keep_days",
    "MOF_BACKTEST_SKILL": "backtest_skill",
    "MOF_MCP_REDACT_KEEP_QUERY": "redact_keep_query",
}

COMMENTED = re.findall(r"^# (MOF_[A-Z0-9_]+)=(\S+(?: \w+=\S+)*)$", ENV_EXAMPLE, re.MULTILINE)


def test_removed_variables_are_not_documented_as_settings():
    assert not set(REMOVED_MARKET_VARIABLES) & set(re.findall(r"\bMOF_[A-Z0-9_]+\b", ENV_EXAMPLE))


def test_every_env_example_variable_is_read_by_the_server():
    named = set(re.findall(r"\bMOF_[A-Z0-9_]+\b", ENV_EXAMPLE)) - DEPLOYMENT_ONLY
    assert sorted(named - set(SERVER_VARS)) == []


def test_env_example_has_no_uncommented_assignment():
    active = [line for line in ENV_EXAMPLE.splitlines() if re.match(r"^\s*[A-Za-z_][A-Za-z0-9_]*\s*=", line)]
    assert active == []


def test_field_map_covers_every_server_variable():
    assert sorted(FIELDS) == SERVER_VARS


@pytest.mark.parametrize(("name", "value"), [(n, v) for n, v in COMMENTED if n not in DEPLOYMENT_ONLY])
def test_env_example_defaults_match_settings(name, value):
    from myopenfund_mcp.config import Settings

    default = getattr(Settings(), FIELDS[name])
    if isinstance(default, frozenset):  # a set: the example, read by the server, gives it back
        assert Settings.from_env({name: value}).redact_keep_query == default
    elif isinstance(default, tuple) and default:
        assert value == ",".join(default)
    elif default is None or default in ("", ()):  # no default: the example shows a placeholder value
        assert "<" in value, f"{name} has no default; its example must be a <placeholder>"
    elif isinstance(default, bool):  # written as the server reads it: true / false
        assert value == str(default).lower()
    else:
        assert value == str(default)


def test_every_server_variable_has_a_commented_example():
    assert sorted({n for n, _ in COMMENTED} - DEPLOYMENT_ONLY) == SERVER_VARS
