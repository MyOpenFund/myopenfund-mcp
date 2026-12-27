"""The MCP Registry entry (`server.json`) installs a working server: the package's extras, and the environment
variables a stdio user sets to turn the toolsets on, in step with Settings and pyproject."""
import dataclasses
import json
import re
import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from test_docs import FIELDS, SERVER_VARS

from myopenfund_mcp import config
from myopenfund_mcp.config import Settings

ROOT = Path(__file__).resolve().parent.parent
SERVER = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
(PACKAGE,) = SERVER["packages"]
DECLARED = {v["name"]: v for v in PACKAGE.get("environmentVariables", [])}
#: read by market-data's and macro-data's live adapters from the server's environment, not by Settings
PROVIDER_KEYS = {"TIINGO_API_KEY", "MASSIVE_API_KEY", "FRED_API_KEY"}
#: the variables that turn a toolset on (config.py and the README's "Configuration and limits")
TOOLSET_GATES = {"MOF_VAULT_DATABASE_URL", "MOF_COMPANIES_CATALOG", "MOF_COMPANIES_DATA_ROOT", "MOF_SEC_CONTACT",
                 "MOF_RAG_QDRANT_HOST", "MOF_RAG_COLLECTION", "MOF_RAG_MODEL_CACHE"}
#: secret Settings fields a registry (stdio) install never needs: the HTTP transport's client tokens
HTTP_ONLY = {"MOF_MCP_TOKENS"}
FIELD_OF = {f.name: f for f in dataclasses.fields(Settings)}
CHOICES = {"MOF_COMPANIES_SOURCE": config.COMPANIES_SOURCES, "MOF_MARKET_SOURCE": config.MARKET_SOURCES,
           "MOF_MACRO_SOURCE": config.MACRO_SOURCES}


def _secret_vars() -> set[str]:
    return {name for name, attr in FIELDS.items() if not FIELD_OF[attr].repr}


def test_the_install_brings_every_toolset_extra():
    assert PACKAGE["registryType"] == "pypi" and PACKAGE["identifier"] == "myopenfund-mcp"
    assert PACKAGE["transport"] == {"type": "stdio"}
    assert PACKAGE["runtimeHint"] == "uvx"
    (arg,) = PACKAGE["runtimeArguments"]
    # --with, not --from: clients append `identifier==version`, which --from would read as the command name
    assert arg["type"] == "named" and arg["name"] == "--with"
    requirement = Requirement(arg["value"])
    assert requirement.name == "myopenfund-mcp" and not requirement.specifier  # the version is the client's pin
    extras = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["optional-dependencies"]
    assert requirement.extras == set(extras) - {"dev"}


def test_every_declared_variable_is_read_by_the_server():
    unknown = sorted(set(DECLARED) - set(SERVER_VARS) - PROVIDER_KEYS)
    assert unknown == []
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for name in DECLARED:
        assert f"`{name}`" in readme, name


def test_the_toolset_variables_and_the_secrets_are_declared():
    assert sorted(TOOLSET_GATES - set(DECLARED)) == []
    assert sorted(_secret_vars() - HTTP_ONLY - set(DECLARED)) == []
    assert sorted(PROVIDER_KEYS - set(DECLARED)) == []
    assert not HTTP_ONLY & set(DECLARED)


def test_secret_flags_follow_settings():
    secret = {name for name, v in DECLARED.items() if v.get("isSecret")}
    assert secret == (_secret_vars() & set(DECLARED)) | PROVIDER_KEYS


def test_only_the_sec_contact_is_required():
    # the one toolset that needs no infrastructure: without it a registry install serves server_info alone
    assert {name for name, v in DECLARED.items() if v.get("isRequired")} == {"MOF_SEC_CONTACT"}


def test_formats_choices_and_defaults_follow_settings():
    defaults = Settings()
    for name, var in DECLARED.items():
        assert len(var.get("description", "")) >= 20, name
        if name in PROVIDER_KEYS:
            assert "default" not in var and var.get("format", "string") == "string", name
            continue
        attr = FIELDS[name]
        default = getattr(defaults, attr)
        kind = type(default)
        expected = ("boolean" if kind is bool else "number" if kind in (int, float)
                    else "filepath" if re.search(r"_(DIR|ROOT|CACHE)$", name) else "string")
        assert var.get("format", "string") == expected, name
        if name in CHOICES:
            assert tuple(var["choices"]) == CHOICES[name], name
        else:
            assert "choices" not in var, name
        if default is None:
            assert "default" not in var, name
        elif "default" in var or name in CHOICES or kind is bool:  # a tuning number may leave it to the server
            shown = str(default).lower() if kind is bool else str(default)
            assert var.get("default") == shown, name
