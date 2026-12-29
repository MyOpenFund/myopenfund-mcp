"""Backtests in the background, with a stub in place of quant-lab: what a run is given, how it ends, what it
leaves behind, and whose it is."""
import json
import logging
import os
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastmcp.exceptions import ToolError

from myopenfund_mcp.backtest import jobs
from myopenfund_mcp.backtest.jobs import JobPool, JobRunner, child_env
from myopenfund_mcp.backtest.plans import PlanStore

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="process groups and fork")

STUB = (sys.executable, str(Path(__file__).with_name("backtest_stub.py")))
SECRETS = {"TIINGO_API_KEY": "key-one", "MASSIVE_API_KEY": "key-two", "MOF_MCP_TOKENS": "key-three",
           "MOF_VAULT_DATABASE_URL": "key-four", "HTTPS_PROXY": "http://u:key-five@proxy", "NEW_KEY": "key-six",
           "QUANT_LAB_LEDGER": "/elsewhere"}


def read_status(folder):
    return json.loads((folder / "status.json").read_text())


def wait(condition, seconds=15):
    until = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < until, "waited too long"
        time.sleep(0.02)


def alive(pid):
    """Whether a process runs (one that ended and that nobody has collected yet does not)."""
    try:
        os.kill(pid, 0)
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] != "Z"
    except ProcessLookupError:
        return False
    except FileNotFoundError:
        return Path("/proc/self").exists() is False


class Bench:
    def __init__(self, tmp_path):
        self.root = tmp_path / "root"
        self.source = tmp_path / "frozen"
        self.source.mkdir()
        (self.source / "prices.parquet").write_bytes(b"prices")
        self.pools = []

    def pool(self, **kw):
        pool = JobPool(self.root, **{"command": STUB, "timeout_s": 60, "env": {**os.environ, **SECRETS}, **kw})
        self.pools.append(pool)
        return pool

    def runner(self, pool, client=None, up_to_date=lambda out, ledger: True):
        return JobRunner(PlanStore(self.root, client), pool, read_status=read_status, up_to_date=up_to_date)

    def plan(self, mode, client=None, note=""):
        return PlanStore(self.root, client).save(f"# {mode}\n{note}", mode.ljust(64, "0"), self.source, "b" * 64,
                                                 idea_id="idea")

    def pids(self, runner, run_id):
        folder = runner.out_dir(run_id).parent / "pids"
        # a file still empty was created and not written yet: its process is not there to be seen
        return {p.name: int(pid) for p in folder.iterdir() if (pid := p.read_text())} if folder.exists() else {}


@pytest.fixture
def bench(tmp_path):
    bench = Bench(tmp_path)
    yield bench
    for pool in bench.pools:
        pool.stop_all()
    for file in bench.root.glob("**/pids/*"):  # nothing a test started may outlive it
        assert not alive(int(file.read_text())), file
    assert [p.name for p in (bench.root / "active").glob("*.*-*")] == []


def finish(runner, run_id):
    wait(lambda: runner.status(run_id)["state"] != "running")
    wait(lambda: not runner.pool.is_live(f"{runner.store.key}.{run_id}"))
    return runner.status(run_id)


def error(call, *args):
    with pytest.raises(ToolError) as exc:
        call(*args)
    return str(exc.value)


# --- what a run is given ---------------------------------------------------------------------------------


def test_a_run_completes_and_gets_the_command_of_the_plan(bench):
    runner = bench.runner(bench.pool())
    plan = bench.plan("ok")
    run_id = runner.start(plan)
    status = finish(runner, run_id)
    assert (run_id, status["state"], status["plan_id"]) == (f"{plan.plan_id}-1", "completed", plan.plan_id)
    assert (status["reason"], status["error"]) == (None, None)
    seen = json.loads((runner.out_dir(run_id).parent / "seen.json").read_text())
    sheet = runner.out_dir(run_id).parent / "plan" / "sheet.yaml"  # the run's own, linked before it started
    assert sheet.read_text() == plan.sheet.read_text()
    assert seen["args"] == ["backtest", "run", str(sheet), "--out", str(runner.out_dir(run_id)),
                            "--ledger", str(runner.store.ledger), "--degraded-ok"]
    assert seen["stdin"] == "" and seen["session"] is True
    assert jobs.COMMAND == (sys.executable, "-m", "quant_lab.cli")


def test_no_key_reaches_the_run_nor_a_file_nor_a_log(bench, caplog, capfd):
    caplog.set_level(logging.DEBUG)
    runner = bench.runner(bench.pool(), "alice")
    run_id = runner.start(bench.plan("ok", "alice"))
    finish(runner, run_id)
    env = json.loads((runner.out_dir(run_id).parent / "seen.json").read_text())["env"]
    allowed = jobs.CHILD_ENV | {"PYTHONSAFEPATH", "PYTHONUNBUFFERED"}
    assert set(env) - allowed <= {"LC_CTYPE", "__CF_USER_TEXT_ENCODING"}  # set by Python or macOS itself
    texts = [p.read_text(errors="replace") for p in bench.root.glob("**/*") if p.is_file()]
    texts += [caplog.text, json.dumps(runner.status(run_id)), *capfd.readouterr()]
    for value in SECRETS.values():
        assert not [t for t in texts if value in t], value
    assert "printed by the run" not in texts[-2]  # over stdio the server's output is the protocol
    assert str(bench.root) not in caplog.text and "alice" not in caplog.text


def test_the_environment_is_a_list_of_what_is_allowed():
    env = child_env({**SECRETS, "PATH": "/bin", "HOME": "/h", "MOF_BACKTEST_DIR": "/x", "AWS_SESSION": "s"})
    assert env == {"PATH": "/bin", "HOME": "/h", "PYTHONSAFEPATH": "1", "PYTHONUNBUFFERED": "1"}


def test_a_module_planted_in_the_run_folder_is_not_imported(bench):
    """``python -m`` puts the working folder first unless told not to."""
    code = "import sys; print('' in sys.path or __import__('os').getcwd() in sys.path)"
    out = subprocess.run([sys.executable, "-c", code], cwd=bench.source, env=child_env(os.environ),
                         capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"


# --- how it ends -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(("mode", "reason", "text"), [
    ("fails", "failed", "[no_prices] nothing to read"), ("dies-first", "failed", "exit code 3"),
    ("crashes", "interrupted", "without finishing"),
])
def test_a_failed_run_says_why(bench, mode, reason, text):
    runner = bench.runner(bench.pool())
    status = finish(runner, runner.start(bench.plan(mode)))
    assert (status["state"], status["reason"]) == ("failed", reason) and text in status["error"]


def test_a_command_that_cannot_start_leaves_nothing(bench):
    runner = bench.runner(bench.pool(command=("/no/such/python",)))
    text = error(runner.start, bench.plan("ok"))
    assert text.startswith("[backend_unavailable]") and "/no/such" not in text
    assert list(runner.store.runs.iterdir()) == []


def test_past_the_time_limit_the_run_and_its_workers_are_stopped(bench):
    runner = bench.runner(bench.pool(timeout_s=1))
    run_id = runner.start(bench.plan("workers"))
    wait(lambda: "worker" in bench.pids(runner, run_id))
    pids = bench.pids(runner, run_id)
    seen = set()
    until = time.monotonic() + 15
    while time.monotonic() < until and runner.pool.is_live(f"local.{run_id}"):
        seen.add(runner.status(run_id)["reason"])
    status = runner.status(run_id)
    assert status["reason"] == "timeout" and "time limit of 1 s" in status["error"]
    assert seen <= {None, "timeout"}  # never read as a run that died by itself, not even for an instant
    wait(lambda: not any(alive(p) for p in pids.values()))


def test_a_run_that_finished_then_hung_keeps_its_result(bench):
    runner = bench.runner(bench.pool(timeout_s=1))
    assert finish(runner, runner.start(bench.plan("completed-then-hangs")))["state"] == "completed"


def test_a_worker_left_behind_by_a_finished_run_is_killed(bench):
    runner = bench.runner(bench.pool())
    run_id = runner.start(bench.plan("leaves-worker"))
    assert finish(runner, run_id)["state"] == "completed"
    worker = bench.pids(runner, run_id)["worker"]
    wait(lambda: not alive(worker))


def test_stop_all_stops_the_runs_and_their_workers_and_starts_no_other(bench):
    runner = bench.runner(bench.pool(concurrency=2))
    first, second = runner.start(bench.plan("workers")), runner.start(bench.plan("hangs"))
    wait(lambda: len(bench.pids(runner, first)) == 2 and bench.pids(runner, second))
    pids = [*bench.pids(runner, first).values(), *bench.pids(runner, second).values()]
    runner.stop_all()
    wait(lambda: not any(alive(p) for p in pids), 2)
    assert {runner.status(r)["reason"] for r in (first, second)} == {"stopped"}
    assert error(runner.start, bench.plan("ok")).startswith("[backtest_busy]")
    runner.stop_all()  # twice is once


# --- how many at once, and the same plan twice -------------------------------------------------------------


def test_over_the_limit_is_busy_for_every_client(bench, monkeypatch):
    monkeypatch.setattr(jobs, "BUSY_WAIT_S", 0.2)
    pool = bench.pool()
    alice, bob = bench.runner(pool, "alice"), bench.runner(pool, "bob")
    run_id = alice.start(bench.plan("hangs", "alice"))
    text = error(bob.start, bench.plan("ok", "bob"))
    assert text.startswith("[backtest_busy]") and "alice" not in text and run_id not in text
    other_server = bench.runner(bench.pool(), "bob")  # the same disk
    assert error(other_server.start, bench.plan("ok", "bob")).startswith("[backtest_busy]")
    assert not bob.store.runs.exists()  # a refusal leaves no run


def test_only_the_allowed_number_starts_from_calls_at_the_same_time(bench, monkeypatch):
    monkeypatch.setattr(jobs, "BUSY_WAIT_S", 0.0)
    runners = [bench.runner(bench.pool(concurrency=2), f"c{i}") for i in range(6)]
    plans = [bench.plan("hangs", f"c{i}") for i in range(6)]

    def start(i):
        try:
            return runners[i].start(plans[i])
        except ToolError as exc:
            return str(exc)[:15]

    with ThreadPoolExecutor(6) as threads:
        answers = list(threads.map(start, range(6)))
    assert answers.count("[backtest_busy]") == 4


def test_a_place_is_free_as_soon_as_the_run_reads_completed(bench):
    runner = bench.runner(bench.pool())
    run_id = runner.start(bench.plan("leaves-worker"))
    wait(lambda: runner.status(run_id)["state"] == "completed")
    assert runner.start(bench.plan("ok"))


def test_a_plan_running_or_completed_is_not_run_twice(bench):
    runner = bench.runner(bench.pool())
    plan = bench.plan("waits")
    run_id = runner.start(plan)
    assert runner.start(plan) == run_id  # a second click, not a busy server
    (runner.store.base / "go").touch()
    finish(runner, run_id)
    assert runner.start(plan) == run_id
    changed = bench.plan("waits", note="label: other\n")  # same plan_id, another thing to show
    assert changed.plan_id == plan.plan_id
    second = runner.start(changed)
    assert second == f"{plan.plan_id}-2" and finish(runner, second)["state"] == "completed"


def test_a_completed_run_whose_answer_would_change_is_run_again(bench):
    asked = []
    runner = bench.runner(bench.pool(), up_to_date=lambda *paths: asked.append(paths) or False)
    plan = bench.plan("waits")
    first = runner.start(plan)
    assert runner.start(plan) == first and asked == []  # still running: a second click
    (runner.store.base / "go").touch()
    finish(runner, first)
    second = runner.start(plan)
    assert second == f"{plan.plan_id}-2" and finish(runner, second)["state"] == "completed"
    assert asked == [(runner.out_dir(first), runner.store.ledger)]


def test_a_failed_run_may_be_run_again(bench):
    runner = bench.runner(bench.pool())
    plan = bench.plan("fails")
    finish(runner, runner.start(plan))
    second = runner.start(plan)
    assert second == f"{plan.plan_id}-2"
    finish(runner, second)


def test_a_plan_saved_again_with_another_brief_is_not_the_one_shown(bench):
    runner = bench.runner(bench.pool())
    shown = bench.plan("ok")
    bench.plan("ok", note="label: other\n")
    assert error(runner.start, shown).startswith("[plan_changed]")
    assert not runner.store.runs.exists()


def test_a_changed_plan_starts_nothing(bench):
    runner = bench.runner(bench.pool())
    plan = bench.plan("ok")
    (plan.data / "prices.parquet").write_bytes(b"other")
    assert error(runner.start, plan).startswith("[plan_changed]")
    assert not runner.store.runs.exists()


# --- whose it is -------------------------------------------------------------------------------------------


def test_a_client_sees_its_own_runs_only(bench):
    pool = bench.pool(concurrency=2)
    alice, bob = bench.runner(pool, "alice"), bench.runner(pool, "bob")
    plan = bench.plan("ok", "alice")
    run_id = alice.start(plan)
    finish(alice, run_id)
    bob.start(bench.plan("hangs", "bob"))
    (alice.store.runs / f"{'e' * 16}-1").symlink_to(alice.store.runs / run_id)
    tries = [run_id, "0" * 16 + "-1", f"../../{alice.store.key}/runs/{run_id}", "..", "", "/", run_id + "/out",
             run_id + "\n", run_id + "\0", plan.plan_id, plan.plan_id + "-0", None, 3]
    words = {error(bob.status, t) for t in tries} | {error(bob.out_dir, t) for t in tries}
    words |= {error(alice.status, f"{'e' * 16}-1")}
    assert len(words) == 1 and words.pop().startswith("[unknown_run]")
    assert error(bob.start, plan).startswith("[unknown_plan]")


def test_the_same_plan_of_two_clients_is_two_runs_and_two_ledgers(bench):
    pool = bench.pool(concurrency=2)
    alice, bob = bench.runner(pool, "alice"), bench.runner(pool, "bob")
    ids = [r.start(bench.plan("ok", c)) for r, c in ((alice, "alice"), (bob, "bob"))]
    assert ids[0] == ids[1] and alice.out_dir(ids[0]) != bob.out_dir(ids[1])
    ledgers = set()
    for r in (alice, bob):
        assert finish(r, ids[0])["state"] == "completed"
        args = json.loads((r.out_dir(ids[0]).parent / "seen.json").read_text())["args"]
        ledgers.add(args[args.index("--ledger") + 1])
    assert len(ledgers) == 2


# --- after the server restarts -----------------------------------------------------------------------------

SERVER = """
import os, sys
sys.path[:0] = {path!r}
from test_backtest_jobs import Bench, STUB, read_status
from myopenfund_mcp.backtest.jobs import JobPool, JobRunner
from myopenfund_mcp.backtest.plans import PlanStore
store = PlanStore({root!r}, None)
runner = JobRunner(store, JobPool({root!r}, command=STUB, timeout_s={timeout}), read_status=read_status,
                   up_to_date=lambda out, ledger: True)
print(runner.start(store.get({plan!r})), flush=True)
sys.stdin.read()
"""


def killed_server(bench, plan, timeout=60, until=lambda run_id: True):
    """Start the plan from another server process, then kill that server; the run_id."""
    code = SERVER.format(path=[str(Path(__file__).parent)], root=str(bench.root), plan=plan.plan_id,
                         timeout=timeout)
    server = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        run_id = server.stdout.readline().strip()
        assert run_id
        wait(lambda: until(run_id))
    finally:
        server.send_signal(signal.SIGKILL)
        server.communicate()
    return run_id


def test_a_status_is_read_after_the_server_restarts(bench, monkeypatch):
    monkeypatch.setattr(jobs, "BUSY_WAIT_S", 0.0)
    plan = bench.plan("waits")
    run_id = killed_server(bench, plan)
    runner = bench.runner(bench.pool())
    wait(lambda: runner.status(run_id)["phase"] == "decisions")
    assert runner.status(run_id)["state"] == "running"
    assert error(runner.start, bench.plan("ok")).startswith("[backtest_busy]")  # it still takes the place
    assert runner.start(plan) == run_id
    (runner.store.base / "go").touch()
    assert finish(runner, run_id)["state"] == "completed"
    monkeypatch.undo()
    again = bench.runner(bench.pool())
    assert again.status(run_id)["state"] == "completed"
    finish(again, again.start(bench.plan("ok")))


def test_the_next_server_keeps_the_time_limit_of_a_run_left_alone(bench):
    runner = bench.runner(bench.pool())
    plan = bench.plan("workers")
    run_id = killed_server(bench, plan, timeout=3, until=lambda r: "worker" in bench.pids(runner, r))
    pids = bench.pids(runner, run_id)
    assert all(alive(p) for p in pids.values())
    after = bench.runner(bench.pool())  # the restarted server: nobody calls it
    wait(lambda: not any(alive(p) for p in pids.values()))
    assert after.status(run_id)["reason"] == "timeout"
    finish(after, after.start(bench.plan("ok")))  # the place is free again, the mark removed


def test_a_run_killed_with_its_server_reads_interrupted(bench):
    runner = bench.runner(bench.pool())
    run_id = killed_server(bench, bench.plan("hangs"), until=lambda r: bench.pids(runner, r))
    os.kill(bench.pids(runner, run_id)["leader"], signal.SIGKILL)
    wait(lambda: runner.status(run_id)["state"] == "failed")
    assert runner.status(run_id)["reason"] == "interrupted"
    finish(runner, runner.start(bench.plan("ok")))


def test_a_number_used_again_by_another_program_is_never_killed(bench):
    """A mark left by a dead run names a process number that may be anyone's by now."""
    pool = bench.pool()
    with pool.guard():
        pass
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    try:
        mark = pool.active / f"local.{'a' * 16}-1"
        mark.write_text(json.dumps({"pid": other.pid, "deadline": 1.0}))
        runner = bench.runner(bench.pool())
        finish(runner, runner.start(bench.plan("ok")))
        assert other.poll() is None and not mark.exists()
    finally:
        other.kill()
        other.wait()


# --- what is removed -----------------------------------------------------------------------------------------


def age(folder, days):
    for file in folder.glob("*.json"):
        os.utime(file, (time.time() - days * 86_400,) * 2)


def test_old_plans_and_runs_are_removed_and_never_the_tries(bench):
    pool = bench.pool(keep_days=30, concurrency=3)
    alice, bob = bench.runner(pool, "alice"), bench.runner(pool, "bob")
    plans = {mode: bench.plan(mode, "alice") for mode in ("ok", "fails", "hangs", "crashes")}
    old, recent, going = (alice.start(plans[m]) for m in ("ok", "fails", "hangs"))
    finish(alice, old), finish(alice, recent)
    theirs = bench.plan("ok", "bob")
    alice.store.ledger.mkdir(exist_ok=True)
    (alice.store.ledger / "entries.jsonl").write_text("tries")
    age(alice.store.ledger, 400)
    for plan in (*plans.values(), theirs):
        age(plan.folder, 40)
    for run_id in (old, going):
        age(alice.store.runs / run_id, 40)
    prices = alice.store.base / "prices"
    kept = len(list(prices.iterdir()))
    pool.prune()
    assert error(alice.status, old).startswith("[unknown_run]")
    assert error(alice.store.get, plans["ok"].plan_id).startswith("[unknown_plan]")
    assert error(alice.store.get, plans["crashes"].plan_id).startswith("[unknown_plan]")
    assert error(bob.store.get, theirs.plan_id).startswith("[unknown_plan]")
    assert alice.status(recent)["state"] == "failed" and alice.store.get(plans["fails"].plan_id)  # its run is recent
    assert alice.status(going)["state"] == "running" and alice.store.get(plans["hangs"].plan_id)
    assert (alice.store.ledger / "entries.jsonl").read_text() == "tries"
    assert len(list(prices.iterdir())) == kept  # still held by the plans kept
    assert [p.name for p in (bob.store.base / "prices").iterdir()] == [".lock"]


def test_nothing_is_removed_by_default(bench):
    pool = bench.pool()
    runner = bench.runner(pool)
    run_id = runner.start(bench.plan("ok"))
    finish(runner, run_id)
    age(runner.store.runs / run_id, 4000)
    pool.prune()
    assert runner.status(run_id)["state"] == "completed"


def test_a_plan_asked_again_is_not_old(bench):
    pool = bench.pool(keep_days=30)
    plan = bench.plan("ok")
    age(plan.folder, 40)
    bench.plan("ok")
    pool.prune()
    assert PlanStore(bench.root, None).get(plan.plan_id)


# --- with the real quant-lab ---------------------------------------------------------------------------------


def test_quant_labs_own_status_is_read(bench):
    real = pytest.importorskip("quant_lab.backtest.jobs")
    runner = JobRunner(PlanStore(bench.root, None), bench.pool())
    run_id = runner.start(bench.plan("dies-first"))
    finish(runner, run_id)
    out = runner.out_dir(run_id)
    real.write_status(out, "completed", "done", 1, 1)
    assert runner.status(run_id)["state"] == "completed"
    real.write_status(out, "running", "nulls", 1, 4)  # its lock is held by nobody
    assert runner.status(run_id)["reason"] == "interrupted"
    assert jobs.quant_lab_up_to_date(out, runner.store.ledger) is False  # no result to compare: run again
