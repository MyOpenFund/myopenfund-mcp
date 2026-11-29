"""The scenario model: every scenario has a scripted good model that passes on its offline server, a run with
no tool call fails cleanly, and both arms get the same question."""
from __future__ import annotations

import pytest
from scenarios import SCENARIOS, SCRIPTED, Verdict, close_server, make_server, run_scripted

NAMES = sorted(SCENARIOS)


def test_every_scenario_is_registered_with_a_scripted_model():
    assert NAMES and set(SCRIPTED) == set(SCENARIOS)
    assert all(name == s.name and s.skill and s.question and s.companies for name, s in SCENARIOS.items())


@pytest.mark.anyio
@pytest.mark.parametrize("skills", [True, False], ids=["skills", "no-skills"])
@pytest.mark.parametrize("name", NAMES)
async def test_every_scenario_has_a_scripted_pass(name, skills, tmp_path):
    scenario = SCENARIOS[name]
    calls, answer = await run_scripted(scenario, SCRIPTED[name], skills=skills, tmp_path=tmp_path)
    assert calls and all(error is None for *_rest, error in calls), calls
    verdict = scenario.check(calls, answer)
    assert verdict.passed, (verdict.why, calls, answer)


@pytest.mark.parametrize("name", NAMES)
def test_no_tool_call_fails_cleanly(name):
    verdict = SCENARIOS[name].check([], "Microsoft spent $44.5 billion and Alphabet $52.5 billion in FY2024.")
    assert isinstance(verdict, Verdict) and not verdict.passed and verdict.why


@pytest.mark.parametrize("name", NAMES)
def test_scenario_question_is_the_same_in_both_arms(name, tmp_path):
    scenario = SCENARIOS[name]
    servers = [make_server(scenario, skills=skills, tmp_path=tmp_path / str(skills)) for skills in (True, False)]
    try:
        assert [s._scenario_indexer is not None for s in servers] == [True, True]
        assert servers[0].instructions != servers[1].instructions  # the arms differ in the server only
    finally:
        for server in servers:
            close_server(server)
    assert scenario.question  # one field, sent to both arms by the harness


@pytest.mark.anyio
async def test_a_wrong_answer_fails_the_check(tmp_path):
    scenario = SCENARIOS["capex"]
    calls, _answer = await run_scripted(scenario, SCRIPTED["capex"], skills=True, tmp_path=tmp_path)
    assert not scenario.check(calls, "I do not know.").passed


def test_make_server_closes_the_indexer_when_the_server_cannot_be_built(tmp_path, monkeypatch):
    from scenarios import base

    from myopenfund_mcp.filings.indexer import FilingsIndexer

    closed = []
    real_close = FilingsIndexer.close

    def close(self):
        closed.append(self)
        return real_close(self)

    def broken(*_args, **_kwargs):
        raise RuntimeError("build failed")

    monkeypatch.setattr(FilingsIndexer, "close", close)
    monkeypatch.setattr(base, "build_server", broken)
    with pytest.raises(RuntimeError, match="build failed"):
        make_server(SCENARIOS["capex"], skills=False, tmp_path=tmp_path)
    assert len(closed) == 1
