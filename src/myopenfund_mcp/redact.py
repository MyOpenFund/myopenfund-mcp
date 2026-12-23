"""Redaction of pipeline texts before they reach the model (deep review 2026-12-03, I8): the error texts
and commands that vault_runs_status relays were written by the ingestion pipelines and may hold
credentials, tokenised URLs, private addresses and local paths.

What goes:
- the password of a URL or of a schemeless `user:password@host` (the whole userinfo of a URL);
- in a URL query, the value of a secret-named parameter (token, password, secret, api_key, key, auth,
  signature, session...) or of any token-like value of 24 characters or more (other values stay:
  `?action=getcompany&CIK=0000320193` still says which document failed);
- the value after a secret-named key (`PGPASSWORD=...`, `db_password: '...'`, `{"api_key": "..."}`,
  `--token ...`), after `Authorization:`, and after `Bearer`/`Token` when it is 16 characters or more;
- known key shapes (AWS `AKIA...`, `sk-...`, GitHub `ghp_...`/`github_pat_...`, Slack `xox?-...`);
- private addresses: IPv4 RFC 1918, loopback, link-local and 100.64.0.0/10 (tailnets), IPv6 ULA
  (fc00::/7) and link-local (fe80::/10);
- the user folder of `/home/<user>` and `/Users/<user>` (becomes `~`).
Public hosts, URL paths, HTTP statuses and error classes stay: they say which source failed and why.
It is a pattern list: a bare secret in a shape it does not know passes through."""
import re
from typing import Any

MARK = "<redacted>"
PRIVATE_IP = "<private-ip>"

_SECRET_WORDS = r"token|passw(?:or)?d|pwd|secret|api[_-]?key|apikey|passphrase|credential|signature"
#: a key naming a secret: any word holding one of the words above, or one of a few short exact words
_KEY = rf"[\w-]*?(?:{_SECRET_WORDS})[\w-]*|auth|session(?:[_-]?id)?"
_QUERY_KEY = re.compile(rf"(?i)(?:{_KEY}|key|sig|code|access[_-]?key)")
_VALUE = r"\"[^\"]*\"|'[^']*'|[^\s&;,\"'}\]]+"

_KNOWN_KEYS = re.compile(
    r"\bAKIA[0-9A-Z]{16}\b|\bsk-[A-Za-z0-9_-]{16,}|\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}"
    r"|\bgithub_pat_\w{20,}|\bxox[abprs]-[A-Za-z0-9-]{10,}")
_AUTHORIZATION = re.compile(r"(?i)(\bauthorization[\"']?\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|\S+(?:\s+[\w.~+/=-]+)?)")
_BEARER = re.compile(r"(?i)\b(bearer|token)\s+(?!<redacted>)[\w.~+/=-]{16,}")
_URL = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]{0,30}://[^\s\"'<>]+")
#: a URL's userinfo with a password, up to the last `@`; a `host:port/` is not one
_USERINFO = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*://)[^/@\s:]+:(?!\d+(?:[/?#]|$))\S*@(?=[^@]*$)")
_QUERY_PAIR = re.compile(r"([?&;])([^=&;#\s]*)=([^&;#\s]*)")
_TOKEN_LIKE = re.compile(r"[\w.~+/%=-]{24,}")
_PAIR = re.compile(rf"(?i)(?<![\w-])({_KEY})(?![\w-])([\"']?\s*[=:]\s*)(?!<redacted>)({_VALUE})")
_FLAG = re.compile(rf"(?i)(?<![\w-])(--(?:{_KEY}))(?![\w-])(\s+)(?![-<])(\S+)")
_SCHEMELESS_USERINFO = re.compile(r"(?<![\w/.:@<-])([\w.-]+):(?!<redacted>)([^\s@/:<]+)@(?=[\w-])")
_HOME = re.compile(r"(?<![\w.])/(?:home|Users)/(?!Shared\b)[^/\s\"']+")
_IPV4 = re.compile(r"(?<![\d.])(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?![\d.])")
_IPV6_PRIVATE = re.compile(r"(?i)(?<![\w:])(?:f[cd][0-9a-f]{2}|fe[89ab][0-9a-f]):[0-9a-f:]*[0-9a-f]")


def _private(a: int, b: int) -> bool:
    return (a == 10 or a == 127 or (a == 172 and 16 <= b <= 31) or (a == 192 and b == 168)
            or (a == 169 and b == 254) or (a == 100 and 64 <= b <= 127))


def _ip(match: re.Match) -> str:
    groups = match.groups()
    if any(len(p) > 1 and p.startswith("0") for p in groups):
        return match.group(0)  # leading zeros: not written as an address
    parts = [int(p) for p in groups]
    if all(p <= 255 for p in parts) and _private(parts[0], parts[1]):
        return PRIVATE_IP
    return match.group(0)


def _query_pair(match: re.Match) -> str:
    sep, key, value = match.groups()
    if value and (_QUERY_KEY.fullmatch(key) or _TOKEN_LIKE.fullmatch(value)):
        value = MARK
    return f"{sep}{key}={value}"


def _url(match: re.Match) -> str:
    url = _USERINFO.sub(lambda m: f"{m.group(1)}{MARK}@", match.group(0))
    return _QUERY_PAIR.sub(_query_pair, url)


def redact(text: str) -> str:
    """`text` with credentials, secret values, private addresses and home folders replaced."""
    text = _KNOWN_KEYS.sub(MARK, text)
    text = _AUTHORIZATION.sub(lambda m: f"{m.group(1)}{MARK}", text)
    text = _BEARER.sub(lambda m: f"{m.group(1)} {MARK}", text)
    text = _URL.sub(_url, text)
    text = _PAIR.sub(lambda m: f"{m.group(1)}{m.group(2)}{MARK}", text)
    text = _FLAG.sub(lambda m: f"{m.group(1)}{m.group(2)}{MARK}", text)
    text = _SCHEMELESS_USERINFO.sub(lambda m: f"{m.group(1)}:{MARK}@", text)
    text = _HOME.sub("~", text)
    text = _IPV4.sub(_ip, text)
    return _IPV6_PRIVATE.sub(PRIVATE_IP, text)


def redact_all(value: Any) -> Any:
    """Every string in `value` (dicts, lists and tuples walked; keys kept) redacted."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {k: redact_all(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_all(v) for v in value]
    return value
