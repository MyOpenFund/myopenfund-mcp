"""Redaction of pipeline texts before they reach the model (deep review 2026-12-03, I8): the error texts
and commands that vault_runs_status relays were written by the ingestion pipelines and may hold
credentials, tokenised URLs, private addresses and local paths.

What goes: a URL's user and password and the value of each query parameter (the names stay), the value
after `token=`, `password=`, `api_key=`, `secret=` (and `:` forms) and after `Bearer`, private IPv4
addresses (RFC 1918, loopback, link-local and the 100.64.0.0/10 shared range a tailnet uses), and the
user folder of a home path (`/home/<user>`, `/Users/<user>` become `~`). Public hosts, URL paths, HTTP
statuses and error classes stay: they say which source failed and why."""
import re
from typing import Any

MARK = "<redacted>"
PRIVATE_IP = "<private-ip>"

_URL = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s\"'<>]+")
_USERINFO = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*://)[^/?#@]*@")
_QUERY_VALUE = re.compile(r"([?&;][^=&;#\s]*=)[^&;#\s]*")
_SECRET_PAIR = re.compile(
    r"(?i)\b(access[_-]?token|refresh[_-]?token|token|password|passwd|pwd|secret|api[_-]?key|apikey|"
    r"client[_-]?secret)(\s*[=:]\s*)(?!<redacted>)[^\s&;,\"']+")
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+(?!<redacted>)[A-Za-z0-9._~+/=-]+")
_HOME = re.compile(r"/(?:home|Users)/[^/\s\"']+")
_IPV4 = re.compile(r"(?<![\d.])(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?![\d.])")


def _private(a: int, b: int) -> bool:
    return (a == 10 or a == 127 or (a == 172 and 16 <= b <= 31) or (a == 192 and b == 168)
            or (a == 169 and b == 254) or (a == 100 and 64 <= b <= 127))


def _ip(match: re.Match) -> str:
    parts = [int(p) for p in match.groups()]
    if all(p <= 255 for p in parts) and _private(parts[0], parts[1]):
        return PRIVATE_IP
    return match.group(0)


def _url(match: re.Match) -> str:
    url = _USERINFO.sub(lambda m: f"{m.group(1)}{MARK}@", match.group(0))
    return _QUERY_VALUE.sub(lambda m: f"{m.group(1)}{MARK}", url)


def redact(text: str) -> str:
    """`text` with credentials, query values, private addresses and home folders replaced."""
    text = _URL.sub(_url, text)
    text = _SECRET_PAIR.sub(lambda m: f"{m.group(1)}{m.group(2)}{MARK}", text)
    text = _BEARER.sub(lambda m: f"{m.group(1)} {MARK}", text)
    text = _HOME.sub("~", text)
    return _IPV4.sub(_ip, text)


def redact_all(value: Any) -> Any:
    """Every string in `value` (dicts, lists and tuples walked; keys kept) redacted."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {k: redact_all(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_all(v) for v in value]
    return value
