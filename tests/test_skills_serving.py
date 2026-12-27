"""Packaged skills: the loader, the tool filter, the serving through the skills extension."""
import hashlib
import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from extras import BACKTEST_INSTALLED, MACRO_INSTALLED, MARKET_INSTALLED
from fakes import FakeVaultReader
from fastmcp import Client
from fastmcp.skills import SkillsClientExtension

import myopenfund_mcp.skills as skills_module
from myopenfund_mcp.auth import hash_token
from myopenfund_mcp.config import ConfigError, Settings
from myopenfund_mcp.server import INSTRUCTIONS, build_server, instructions
from myopenfund_mcp.skills import SKILLS_ROOT, cited_tools, packaged_skills, served_skills

pytestmark = pytest.mark.anyio

ROOT = Path(__file__).resolve().parent.parent
READ_TOKEN = "t-agent-" + "b" * 40
ACT_TOKEN = "t-alice-" + "b" * 40


class _ListingOnlyStore:
    def freshness(self):
        return {"batches": 0, "last_published_at": None}


def _write(root: Path, name: str, body: str, *, frontmatter_name: str | None = None) -> None:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {frontmatter_name or name}\ndescription: Test skill {name}.\n---\n\n{body}\n")


@pytest.fixture
def skills_root(tmp_path, monkeypatch):
    root = tmp_path / "skills"
    root.mkdir()
    _write(root, "figs", "Call `companies_fundamentals(companies=['AAPL'], concepts=['capex'])`.")
    _write(root, "text", "Call `companies_search_filings(query='risk')` then `companies_fetch_filings(...)`.")
    _write(root, "none", "No tool is cited here.")
    (root / "__pycache__").mkdir()
    (root / "__init__.py").write_text("")
    monkeypatch.setattr(skills_module, "packaged_skills", lambda: packaged_skills(root))
    return root


def _server(**kw):
    kw.setdefault("companies_store", _ListingOnlyStore())
    kw.setdefault("filings_indexer", object())
    return build_server(Settings(**{"skills_enabled": True, **kw.pop("settings", {})}), **kw)


async def _listed(server) -> dict:
    async with Client(server, extensions=[SkillsClientExtension()]) as c:
        return {s.frontmatter.name: s for s in await c.list_skills()}


def test_served_skills_needs_every_cited_tool(skills_root):
    skills = packaged_skills(skills_root)
    assert set(skills) == {"figs", "text", "none"}
    assert cited_tools(skills["text"]) == {"companies_search_filings", "companies_fetch_filings"}
    kept = served_skills(skills, frozenset({"companies_fundamentals"}))
    assert set(kept) == {"figs", "none"}


async def test_skills_list_through_the_extension(skills_root):
    server = _server()
    async with Client(server, extensions=[SkillsClientExtension()]) as c:
        listed = {s.frontmatter.name: s for s in await c.list_skills()}
        assert set(listed) == {"figs", "text", "none"}
        for name, skill in listed.items():
            md = next(r for r in skill.resources if r.uri.endswith("/SKILL.md"))
            contents = await c.read_resource(f"skill://{name}/SKILL.md")
            raw = contents[0].text.encode()
            assert md.digest == "sha256:" + hashlib.sha256(raw).hexdigest()


async def test_companies_without_filing_tools_drops_text_skills(skills_root):
    server = build_server(Settings(skills_enabled=True), companies_store=_ListingOnlyStore())
    assert set(await _listed(server)) == {"figs", "none"}


async def test_server_info_lists_the_served_skills(skills_root):
    # no filings indexer here (its info needs a real one): the text skill is not served
    async with Client(build_server(Settings(skills_enabled=True), companies_store=_ListingOnlyStore())) as c:
        info = (await c.call_tool("server_info", {})).data
    assert {s["name"] for s in info["skills"]} == {"figs", "none"}
    one = next(s for s in info["skills"] if s["name"] == "figs")
    assert one["uri"] == "skill://figs/SKILL.md"
    assert one["digest"] == "sha256:" + hashlib.sha256((skills_root / "figs/SKILL.md").read_bytes()).hexdigest()


@pytest.fixture
def http_url(skills_root):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    settings = Settings(transport="http", port=port, skills_enabled=True,
                        tokens=f"alice:{hash_token(ACT_TOKEN)}:act,agent:{hash_token(READ_TOKEN)}:read")
    server = build_server(settings, vault_reader=FakeVaultReader(), companies_store=_ListingOnlyStore(),
                          filings_indexer=object())
    uv = uvicorn.Server(uvicorn.Config(server.http_app(path=settings.path), host="127.0.0.1", port=port,
                                       log_level="warning"))
    thread = threading.Thread(target=uv.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not uv.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            uv.should_exit = True
            pytest.fail("uvicorn did not start")
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{port}{settings.path}"
    finally:
        uv.should_exit = True
        thread.join(timeout=10)


async def test_read_tier_client_sees_text_skills(http_url):
    """companies_fetch_filings is an act-tier tool: the read caller still gets the skill citing it."""
    async with Client(http_url, auth=READ_TOKEN, extensions=[SkillsClientExtension()]) as c:
        assert "companies_fetch_filings" not in {t.name for t in await c.list_tools()}
        names = {s.frontmatter.name for s in await c.list_skills()}
    assert names == {"figs", "text", "none"}


async def test_skills_disabled_serves_nothing(skills_root):
    server = build_server(Settings(skills_enabled=False), companies_store=_ListingOnlyStore())
    async with Client(server) as c:
        caps = c.server_capabilities
        assert "io.modelcontextprotocol/skills" not in (getattr(caps, "extensions", None) or {})
        assert not [r for r in await c.list_resources() if str(r.uri).startswith("skill://")]
        assert (await c.call_tool("server_info", {})).data["skills"] == []


def test_skills_enabled_env(monkeypatch):
    assert Settings.from_env({}).skills_enabled is True
    assert Settings.from_env({"MOF_SKILLS_ENABLED": "false"}).skills_enabled is False


def test_invalid_skill_folder_refuses_to_start(tmp_path):
    _write(tmp_path, "wrongname", "Body.", frontmatter_name="other-name")
    with pytest.raises(ConfigError, match="wrongname"):
        packaged_skills(tmp_path)


REAL_SKILLS = {"company-figures", "point-in-time", "raw-xbrl-facts", "filing-text", "company-tear-sheet",
               "earnings-update", "backtest-panel", "fact-check", "test-an-idea"}
BACKTEST_SKILLS = {"test-an-idea"} if BACKTEST_INSTALLED else set()
MOUNTABLE_SKILLS = REAL_SKILLS - {"test-an-idea"} | BACKTEST_SKILLS
#: what a server serves unless told otherwise: test-an-idea waits for its bench
SERVED_SKILLS = REAL_SKILLS - {"test-an-idea"}
WITHOUT_FILING_TOOLS = {"company-figures", "point-in-time", "raw-xbrl-facts", "backtest-panel"} | BACKTEST_SKILLS


def test_packaged_skills_ignore_non_skill_entries():
    assert SKILLS_ROOT.is_dir()
    # the real package folder (pycache, __init__) loads the 9 skills and nothing else
    assert set(packaged_skills()) == REAL_SKILLS


async def _tool_names(server) -> frozenset[str]:
    async with Client(server) as c:
        return frozenset(t.name for t in await c.list_tools())


async def test_real_skills_are_filtered_by_the_mounted_tools():
    """Spec 7.1 on the packaged skills: companies + filings -> all (test-an-idea with the
    [backtest] extra only); companies only -> those without filing text; nothing mounted -> none."""
    real = packaged_skills()
    every_tool = await _tool_names(_server())
    companies_only = await _tool_names(build_server(Settings(skills_enabled=True), companies_store=_ListingOnlyStore()))
    assert "companies_fetch_filings" in every_tool and "companies_fetch_filings" not in companies_only
    assert set(served_skills(real, every_tool)) == MOUNTABLE_SKILLS
    assert set(served_skills(real, companies_only)) == WITHOUT_FILING_TOOLS
    assert served_skills(real, frozenset()) == {}


async def test_real_skills_through_the_extension():
    """skills/list on the packaged folder: every SKILL.md digest is the sha256 of the bytes read."""
    async with Client(_server(), extensions=[SkillsClientExtension()]) as c:
        listed = {s.frontmatter.name: s for s in await c.list_skills()}
        assert set(listed) == SERVED_SKILLS
        for name, skill in listed.items():
            md = next(r for r in skill.resources if r.uri.endswith("/SKILL.md"))
            raw = (await c.read_resource(f"skill://{name}/SKILL.md"))[0].text.encode()
            assert raw == (SKILLS_ROOT / name / "SKILL.md").read_bytes()
            assert md.digest == "sha256:" + hashlib.sha256(raw).hexdigest()


@pytest.mark.skipif(not BACKTEST_INSTALLED, reason="the [backtest] extra is not installed")
async def test_the_guide_of_quant_lab_is_served_with_the_skill():
    """One text only: the bytes of the installed package, and each file the guide links to is there."""
    import re

    from quant_lab.cli import guide_text

    async with Client(_server(settings={"backtest_skill": True}), extensions=[SkillsClientExtension()]) as c:
        skill = {s.frontmatter.name: s for s in await c.list_skills()}["test-an-idea"]
        served = {r.uri.rsplit("/", 1)[1] for r in skill.resources}
        guide = (await c.read_resource("skill://test-an-idea/from_idea_to_test.md"))[0].text
    assert served == {"SKILL.md", "from_idea_to_test.md", "for_llm_clients.md"}
    assert guide == guide_text("idea")
    assert set(re.findall(r"\]\(([\w.-]+\.md)\)", guide)) <= served


async def test_the_skill_that_tests_ideas_is_served_on_request_only():
    assert Settings().backtest_skill is False and Settings.from_env({"MOF_BACKTEST_SKILL": "true"}).backtest_skill
    assert "test-an-idea" not in await _listed(_server())
    assert ("test-an-idea" in await _listed(_server(settings={"backtest_skill": True}))) is BACKTEST_INSTALLED


async def test_no_other_skill_names_the_one_that_waits():
    for name, skill in packaged_skills().items():
        if name != "test-an-idea":
            assert b"test-an-idea" not in b"".join(skill.files.values()), name


async def test_the_skill_that_tests_ideas_needs_its_four_tools():
    skill = packaged_skills()["test-an-idea"]
    four = {"backtest_prepare", "backtest_run", "backtest_status", "backtest_report"}
    assert cited_tools(skill) == four
    for missing in four:
        assert served_skills({"x": skill}, frozenset(four - {missing})) == {}


def test_pyproject_fastmcp_floor():
    text = (ROOT / "pyproject.toml").read_text()
    assert 'dependencies = ["fastmcp>=4.2.6,<5"]' in text


SKILLS_SENTENCE = "Skills (skill:// resources) explain how to answer common analyst questions with these tools."


def test_instructions_point_to_skills():
    assert SKILLS_SENTENCE in INSTRUCTIONS
    assert INSTRUCTIONS == instructions(skills_enabled=True)


def test_instructions_without_skills_never_mention_them():
    """MOF_SKILLS_ENABLED=false (the bench's without-skill arm): no skill:// in the system message."""
    off = instructions(skills_enabled=False)
    assert "skill" not in off.lower()
    assert off == INSTRUCTIONS.replace(" " + SKILLS_SENTENCE, "")


def test_the_server_sends_the_instructions_its_settings_call_for():
    on = build_server(Settings(skills_enabled=True), companies_store=_ListingOnlyStore())
    off = build_server(Settings(skills_enabled=False), companies_store=_ListingOnlyStore())
    # A store without SEC access mounts no filing tools, nor a missing extra its own: the instructions do not name them.
    assert on.instructions == instructions(skills_enabled=True, filings=False, market=MARKET_INSTALLED, macro=MACRO_INSTALLED,
                                        backtest=BACKTEST_INSTALLED)
    assert off.instructions == instructions(skills_enabled=False, filings=False, market=MARKET_INSTALLED, macro=MACRO_INSTALLED,
                                        backtest=BACKTEST_INSTALLED)
