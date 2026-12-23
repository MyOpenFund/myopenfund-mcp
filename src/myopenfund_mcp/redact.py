"""Redaction of pipeline texts before they reach the model (deep review 2026-12-03, I8): the error texts
and commands that vault_runs_status relays were written by the ingestion pipelines and may hold
credentials, tokenised URLs, private addresses and local paths.

What goes:
- the password of a URL or of a schemeless `user:password@host` (the whole userinfo of a URL);
- in a URL query, the value of a secret-named parameter (token, password, secret, api_key, auth,
  signature, session; key, sig and code when 8 characters or more) or of any token-like value of 32
  characters or more without a dot (other values stay:
  `?action=getcompany&CIK=0000320193` still says which document failed);
- the value after a secret-named key (`PGPASSWORD=...`, `db_password: '...'`, `{"api_key": "..."}`,
  `--token ...`; a bare `token`, `auth` or `session` only with `=`, since `token: expected str` is
  prose), after `Authorization:`, and after `Bearer`/`Token` when it is 16 characters or more. A
  quoted value keeps its quotes;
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

#: a word holding one of these names a secret, with `=` or `:` (PGPASSWORD, db_password, X_API_KEY)
_SECRET_PARTS = ("password", "passwd", "pwd", "secret", "apikey", "api_key", "api-key", "passphrase",
                 "credential", "signature", "access_key", "access-key", "private_key", "private-key")
#: exact keys that name a secret with `=` only (`token: expected str` is prose, `token=abc` is not)
_SECRET_EQ_ONLY = frozenset({"token", "auth", "session", "sessionid", "session_id", "credential"})
#: words holding "token" that count a thing, not a secret
_NOT_SECRET = re.compile(r"(?i)tokens|token_?count|tokeni[sz]er|max_?token")
#: in a URL query, these keys too name a secret when their value is 8 characters or more
_QUERY_SHORT = frozenset({"key", "sig", "code"})

#: a quoted value (escapes allowed, never past a line end) or a bare one
_VALUE = r"\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*'|[^\s&;,\"'}\]]+"
_KNOWN_KEYS = re.compile(
    r"\bAKIA[0-9A-Z]{16}\b|\bsk-[A-Za-z0-9_-]{16,}|\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}"
    r"|\bgithub_pat_\w{20,}|\bxox[abprs]-[A-Za-z0-9-]{10,}")
_AUTHORIZATION = re.compile(r"(?i)(\bauthorization[\"']?[ \t]*[:=][ \t]*)(\"[^\"\n]*\"|'[^'\n]*'|\S+(?:[ \t]+[\w.~+/=-]+)?)")
_BEARER = re.compile(r"(?i)\b(bearer|token)[ \t]+(?!<redacted>)[\w.~+/=-]{16,}")
_URL = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]{0,30}://[^\s\"'<>]+")
#: a URL's userinfo (empty user allowed), up to its last `@`; `host.name:port/` is not one
_USERINFO = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*://)(?![\w-]*\.[\w.-]*:\d+(?:[/?#]|$))[^/@\s:]*:\S*@(?=[^@]*$)")
_QUERY_PAIR = re.compile(r"([?&;])([^=&;#\s]{0,64})=([^&;#\s]*)")
_TOKEN_LIKE = re.compile(r"[A-Za-z0-9_~+/%=-]{32,}")
#: a key is one bounded word, checked in Python (`_secret_key`): no backtracking over long runs
_PAIR = re.compile(rf"(?<![\w-])([\w-]{{1,64}})(?![\w-])([\"']?)([ \t]*[=:][ \t]*)(?!<redacted>)({_VALUE})")
_FLAG = re.compile(rf"(?<![\w-])--([\w-]{{1,64}})(?![\w-])([ \t]+)(?![-<])({_VALUE})")
_SCHEMELESS_USERINFO = re.compile(r"(?<![\w/.:@<-])([A-Za-z_][\w.-]{0,63}):(?!<redacted>)([^\s@/:<]{1,256})@(?=[A-Za-z])")
_HOME = re.compile(r"(?<![\w.])/(?:home|Users)/(?!Shared\b)[^/\s\"']+")
_IPV4 = re.compile(r"(?<![\d.])(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?![\d.])")
_IPV6_PRIVATE = re.compile(r"(?i)(?<![\w:])(?:f[cd][0-9a-f]{2}|fe[89ab][0-9a-f]):[0-9a-f:]*[0-9a-f]")


def _secret_key(key: str, *, equals: bool) -> bool:
    lowered = key.lower()
    if _NOT_SECRET.search(lowered):
        return False
    if lowered in _SECRET_EQ_ONLY:
        return equals
    if any(part in lowered for part in _SECRET_PARTS):
        return True
    # a word ending in token (ACCESS_TOKEN, refresh-token, authToken), or a token segment
    return lowered.endswith("token") or "token_" in lowered or "_auth" in lowered


def _masked(value: str) -> str:
    """The mark, inside the value's quotes when it had some (embedded JSON keeps parsing)."""
    return f"{value[0]}{MARK}{value[0]}" if value[:1] in ("'", '"') else MARK


def _pair(match: re.Match) -> str:
    key, quote, sep, value = match.groups()
    if not _secret_key(key, equals="=" in sep or bool(quote)):  # a quoted key is data, not prose
        return match.group(0)
    return f"{key}{quote}{sep}{_masked(value)}"


def _flag(match: re.Match) -> str:
    key, space, value = match.groups()
    if not _secret_key(key, equals=True):
        return match.group(0)
    return f"--{key}{space}{_masked(value)}"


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
    lowered = key.lower()
    if value and (_secret_key(key, equals=True) or (lowered in _QUERY_SHORT and len(value) >= 8)
                  or _TOKEN_LIKE.fullmatch(value)):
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
    text = _PAIR.sub(_pair, text)
    text = _FLAG.sub(_flag, text)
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
