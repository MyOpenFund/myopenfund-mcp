"""Packaged Agent Skills (SEP-2640) and the provider that serves those whose tools are mounted."""
from __future__ import annotations

import importlib.util
import re
from collections.abc import Mapping
from pathlib import Path

from fastmcp import FastMCP
from fastmcp.server.context import reset_transport, set_transport
from fastmcp.skills import Skill
from fastmcp.skills.provider import SkillCatalogProvider

from ..config import ConfigError

SKILLS_ROOT = Path(__file__).resolve().parent

TOOL_NAME = re.compile(r"\b(server_info|(?:vault|rag|companies|datasets|backtest)_[a-z_]+)\b")

#: files a skill takes from an installed package, so that a text has one home: quant-lab's guide of the
#: conversation, and the guide to results it links to
GUIDES = {"test-an-idea": ("quant_lab", "guides", ("from_idea_to_test.md", "for_llm_clients.md"))}

_TEXT_ERRORS = (UnicodeDecodeError,)


def packaged_skills(root: Path = SKILLS_ROOT) -> dict[str, Skill]:
    """One skill per sub-folder of ``root`` holding a SKILL.md, by folder name.

    Other entries (``__pycache__``, ``__init__.py``) are not skills. An invalid skill folder refuses
    to start: ConfigError naming it."""
    skills: dict[str, Skill] = {}
    for folder in sorted(root.iterdir()):
        if not folder.is_dir() or not (folder / "SKILL.md").is_file():
            continue
        try:
            skills[folder.name] = _with_guides(Skill.from_directory(folder))
        except (OSError, ValueError) as exc:
            reason = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
            raise ConfigError(f"packaged skill folder {folder.name!r} is not a valid Agent Skill: "
                              f"{reason}") from None
    return skills


def _with_guides(skill: Skill) -> Skill:
    """The skill with the files of ``GUIDES``. Without their package it stays as it is: its tools are not mounted
    then, so it is not served."""
    package, where, names = GUIDES.get(skill.name, (None, "", ()))
    if package is None or (spec := importlib.util.find_spec(package)) is None:
        return skill
    folder = Path(spec.origin).parent / where
    return Skill.from_files({**skill.files, **{name: (folder / name).read_bytes() for name in names}})


def cited_tools(skill: Skill) -> frozenset[str]:
    """Every tool name written in any text file of the skill."""
    found: set[str] = set()
    for content in skill.files.values():
        try:
            text = content.decode("utf-8")
        except _TEXT_ERRORS:
            continue
        found.update(TOOL_NAME.findall(text))
    return frozenset(found)


def served_skills(skills: Mapping[str, Skill], mounted: frozenset[str]) -> dict[str, Skill]:
    """The skills whose every cited tool is mounted on this server."""
    return {path: skill for path, skill in skills.items() if cited_tools(skill) <= mounted}


class MountedToolSkills(SkillCatalogProvider):
    """Serves the packaged skills whose cited tools the server mounts.

    The tool list is the server's own, not the caller's: a read-tier caller is not shown fewer
    skills because a tool is restricted to a higher tier. Computed once, at the first request."""

    def __init__(self, server: FastMCP, skills: Mapping[str, Skill]) -> None:
        super().__init__()
        self._server = server
        self._packaged = dict(skills)
        self._served: dict[str, Skill] | None = None

    async def load_skills(self) -> dict[str, Skill]:
        if self._served is None:
            # FastMCP.list_tools (and each mounted server's) hides the tools the caller's tier cannot
            # call; the stdio transport marker is what turns that filter off. The skills a server
            # offers must not depend on who asks: the tool itself still checks the tier when called.
            marker = set_transport("stdio")
            try:
                tools = await self._server.list_tools(run_middleware=False)
            finally:
                reset_transport(marker)
            self._served = served_skills(self._packaged, frozenset(t.name for t in tools))
        return self._served
