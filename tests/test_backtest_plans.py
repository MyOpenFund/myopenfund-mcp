"""The backtest folder: plans by content, one tree per client, no way out of it by an id, a name or a link.
Runs without quant-lab."""
import hashlib
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import AccessToken

from myopenfund_mcp.backtest.plans import PlanStore, data_file, store_for
from myopenfund_mcp.config import Settings

SHEET = "id: dips\nsources: {prices: {config: {path: data/prices.parquet}}}\n"
SHEET_HASH, FROZEN_HASH = "a" * 64, "b" * 64


def frozen(tmp_path, content=b"prices", name="frozen"):
    folder = tmp_path / name
    (folder / "parts").mkdir(parents=True, exist_ok=True)
    (folder / "prices.parquet").write_bytes(content)
    (folder / "parts" / "SPY.parquet").write_bytes(b"part")
    return folder


def save(store, tmp_path, **kw):
    args = {"sheet_text": SHEET, "sheet_hash": SHEET_HASH, "frozen": frozen(tmp_path),
            "frozen_sha256": FROZEN_HASH, "idea_id": "dips", **kw}
    return store.save(**args)


@pytest.fixture
def root(tmp_path):
    return tmp_path / "root"


def message(call, *args):
    with pytest.raises(ToolError) as exc:
        call(*args)
    return str(exc.value)


def test_a_plan_is_named_by_its_sheet_and_its_data(root, tmp_path):
    plan = save(PlanStore(root, None), tmp_path, details={"recap": "é"})
    assert plan.plan_id == hashlib.sha256((SHEET_HASH + FROZEN_HASH).encode()).hexdigest()[:16]
    again = PlanStore(root, None).get(plan.plan_id)
    assert again == plan and again.details == {"recap": "é"} and again.idea_id == "dips"
    assert again.sheet.read_text() == SHEET
    assert (again.data / "prices.parquet").read_bytes() == b"prices"
    assert (again.data / "parts" / "SPY.parquet").read_bytes() == b"part"
    assert {p.name for p in plan.folder.parent.iterdir()} == {plan.plan_id, ".lock"}  # nothing temporary left


def test_the_same_plan_is_returned_and_another_brief_replaces_it(root, tmp_path):
    store = PlanStore(root, None)
    first = save(store, tmp_path)
    assert save(store, tmp_path) == first
    other = save(store, tmp_path, sheet_text=SHEET + "label: other\n")
    assert other.plan_id == first.plan_id and other.sheet.read_text().endswith("label: other\n")
    assert store.get(first.plan_id) == other


def test_saving_one_plan_from_many_calls_at_once(root, tmp_path):
    store, source = PlanStore(root, None), frozen(tmp_path)
    with ThreadPoolExecutor(8) as pool:
        saved = list(pool.map(lambda i: store.save(SHEET, SHEET_HASH, source, FROZEN_HASH, idea_id="dips"),
                              range(24)))
    assert {p.plan_id for p in saved} == {store.get(saved[0].plan_id).plan_id}


def _edit_data(p):
    (p.data / "prices.parquet").write_bytes(b"other!")


def _add_data(p):
    (p.data / "more.parquet").write_bytes(b"x")


def _drop_data(p):
    (p.data / "parts" / "SPY.parquet").unlink()


def _edit_sheet(p):
    p.sheet.write_text(SHEET + "costs: 0\n")


def _link_data(p):
    outside = p.folder.parent / "same"
    outside.write_bytes(b"prices")  # the same bytes, but they may change after the check
    (p.data / "prices.parquet").unlink()
    (p.data / "prices.parquet").symlink_to(outside)


def _record(p, **change):
    file = p.folder / "plan.json"
    file.write_text(json.dumps({**json.loads(file.read_text()), **change}))


@pytest.mark.parametrize("change", [
    _edit_data, _add_data, _drop_data, _edit_sheet, _link_data,
    lambda p: _record(p, sheet_hash="c" * 64), lambda p: _record(p, files={}),
    lambda p: (p.folder / "plan.json").write_text("{"), lambda p: (p.folder / "plan.json").write_text("[]"),
    lambda p: (p.folder / "plan.json").unlink(),
])
def test_a_changed_plan_is_refused_then_repaired_by_preparing_again(root, tmp_path, change):
    store = PlanStore(root, None)
    plan = save(store, tmp_path)
    change(plan)
    assert message(store.get, plan.plan_id).startswith("[plan_changed]")
    assert save(store, tmp_path).files == plan.files
    assert store.get(plan.plan_id).sheet.read_text() == SHEET


def test_ids_and_names_that_are_not_ours_get_the_same_words(root, tmp_path):
    alice, bob = PlanStore(root, "alice"), PlanStore(root, "bob")
    plan = save(alice, tmp_path)
    save(bob, tmp_path, sheet_hash="d" * 64)
    (root / "secret").mkdir()
    (alice.base / "plans" / ("e" * 16)).symlink_to(plan.folder)
    tries = [plan.plan_id, "0" * 16, "e" * 16, "", ".", "..", "../plans/" + plan.plan_id, "../../secret",
             f"../../{alice.key}/plans/{plan.plan_id}", str(plan.folder), plan.plan_id + "/", plan.plan_id + "\n",
             plan.plan_id + "\0", plan.plan_id.upper() + "x", "٣" * 16, None, 7]
    words = {message(bob.get, t) for t in tries}
    words |= {message(alice.get, "e" * 16)}  # a link in one's own tree
    assert len(words) == 1 and words.pop().startswith("[unknown_plan]")


def test_a_linked_client_folder_is_not_followed(root, tmp_path):
    alice, bob = PlanStore(root, "alice"), PlanStore(root, "bob")
    plan = save(alice, tmp_path)
    bob.base.symlink_to(alice.base)
    assert message(bob.get, plan.plan_id).startswith("[unknown_plan]")
    assert bob.latest("dips") is None
    with pytest.raises(OSError):
        save(bob, tmp_path)


@pytest.mark.parametrize("client", ["..", ".", "local", "Alice", "alice", "alice.", "a" * 32])
def test_every_client_has_its_own_tree(root, client):
    others = [None, "..", ".", "local", "Alice", "alice", "alice.", "a" * 32]
    others.remove(client)
    mine = PlanStore(root, client)
    assert mine.base.parent == root.resolve() / "clients"
    for other in (PlanStore(root, o) for o in others):
        assert mine.base.name.lower() != other.base.name.lower() and mine.ledger != other.ledger


def test_an_http_call_never_reaches_the_local_tree(root):
    http = Settings(transport="http", backtest_dir=str(root))
    token = AccessToken(token="t", client_id="local", scopes=["read"], expires_at=None)
    assert store_for(http, token).base != store_for(Settings(backtest_dir=str(root)), None).base
    assert message(store_for, http, None).startswith("[unknown_plan]")
    with pytest.raises(ValueError):
        PlanStore(root, "")


def test_a_link_in_the_frozen_folder_is_refused(root, tmp_path):
    source = frozen(tmp_path)
    (source / "x").symlink_to("/etc/hostname")
    with pytest.raises(ValueError):
        PlanStore(root, None).save(SHEET, SHEET_HASH, source, FROZEN_HASH, idea_id="dips")
    assert list((root / "local" / "plans").iterdir()) == []


def test_latest_gives_the_newest_plan_of_an_idea(root, tmp_path, monkeypatch):
    store = PlanStore(root, "alice")
    assert store.latest("dips") is None
    save(store, tmp_path)
    second = save(store, tmp_path, sheet_hash="c" * 64)
    save(store, tmp_path, sheet_hash="d" * 64, idea_id="../dips")
    assert store.latest("dips") == second
    assert store.latest("../dips").sheet_hash == "d" * 64  # compared, never a path
    assert PlanStore(root, "bob").latest("dips") is None
    # the next version reads the earlier plan's data
    third = store.save(SHEET, "f" * 64, second.data, second.frozen_sha256, idea_id="dips")
    assert (third.data / "prices.parquet").read_bytes() == b"prices"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
def test_the_folders_are_private(root, tmp_path):
    plan = save(PlanStore(root, "alice"), tmp_path)
    here = plan.folder
    while here != root.resolve().parent:
        assert here.stat().st_mode & 0o077 == 0, here
        here = here.parent


# --- the person's own file -------------------------------------------------------------------------------


@pytest.fixture
def shared(tmp_path):
    folder = tmp_path / "shared"
    (folder / "sub").mkdir(parents=True)
    (folder / "spy.csv").write_text("date,close\n")
    (folder / "sub" / "qqq.csv").write_text("date,close\n")
    (tmp_path / "secret.csv").write_text("secret")
    (tmp_path / "shared-too").mkdir()
    (tmp_path / "shared-too" / "x.csv").write_text("secret")
    (folder / "link.csv").symlink_to(tmp_path / "secret.csv")
    (folder / "inside.csv").symlink_to(folder / "spy.csv")
    (folder / "up").symlink_to(tmp_path)
    if hasattr(os, "mkfifo"):
        os.mkfifo(folder / "pipe")
    return folder


def test_over_http_no_file_is_read_without_a_data_folder(shared):
    http = Settings(transport="http")
    assert message(data_file, str(shared / "spy.csv"), http).startswith("[file_not_allowed]")


@pytest.fixture
def by_client(shared, tmp_path):
    """``shared`` as the data folder of an HTTP server: a folder for alice, one for bob, one for all."""
    for who in ("alice", "bob", "shared"):
        (shared / who / "sub").mkdir(parents=True)
        (shared / who / f"{who}.csv").write_text("date,close\n")
    (shared / "alice" / "sub" / "deep.parquet").write_text("x")
    (shared / "alice" / "notes.txt").write_text("private")
    (shared / "alice" / "to_bob.csv").symlink_to(shared / "bob" / "bob.csv")
    (shared / "alice" / "out.csv").symlink_to(tmp_path / "secret.csv")
    (shared / "alice" / "all.csv").symlink_to(shared / "shared" / "shared.csv")
    if hasattr(os, "mkfifo"):
        os.mkfifo(shared / "alice" / "pipe.csv")
    return Settings(transport="http", backtest_data_dir=str(shared), backtest_dir=str(tmp_path / "root"))


def test_over_http_a_client_reads_its_folder_and_the_shared_one(by_client, shared, tmp_path):
    for name in ("alice.csv", "sub/deep.parquet", "sub/../alice.csv", "shared.csv", "shared/shared.csv", "all.csv",
                 str(shared / "alice" / "alice.csv"), str(shared / "shared" / "shared.csv")):
        assert data_file(name, by_client, "alice").is_file(), name
    refused = ["../bob/bob.csv", "bob/bob.csv", "bob.csv", str(shared / "bob" / "bob.csv"), "to_bob.csv", "out.csv",
               "../spy.csv", "spy.csv", str(shared / "spy.csv"), "missing.csv", "notes.txt", "sub", "", ".", "pipe.csv",
               "alice.csv\0", "~/x.csv", "/etc/hostname", "x" * 5000, "shared/../bob/bob.csv"]
    words = {message(data_file, name, by_client, "alice") for name in refused}
    words |= {message(data_file, "alice.csv", by_client, who) for who in (
        "carol", "..", ".", "Alice", "alice.", "shared", "Shared")}  # no folder of theirs, or not one to have
    assert len(words) == 1  # missing, forbidden and of the wrong kind cannot be told apart
    assert words.pop().startswith("[file_not_allowed]")
    assert data_file("shared.csv", by_client, "carol").is_file()


def test_over_http_the_plans_of_other_clients_are_not_data_files(tmp_path):
    data = tmp_path / "data"
    (data / "bob").mkdir(parents=True)
    http = Settings(transport="http", backtest_data_dir=str(data), backtest_dir=str(data / "bob" / "root"))
    plan = save(PlanStore(data / "bob" / "root", "alice"), tmp_path)
    assert message(data_file, str(plan.data / "prices.parquet"), http, "bob").startswith("[file_not_allowed]")


def test_over_stdio_the_local_user_names_any_file(shared, tmp_path):
    assert data_file(str(shared / "link.csv"), Settings()) == (tmp_path / "secret.csv").resolve()
    assert message(data_file, "spy.csv", Settings()).startswith("[invalid_argument]")
    assert data_file("spy.csv", Settings(backtest_data_dir=str(shared))).name == "spy.csv"
    assert message(data_file, str(shared / "missing.csv"), Settings()).startswith("[not_found]")
    assert message(data_file, str(shared), Settings()).startswith("[not_found]")


# --- one copy of the same prices, and what is removed ---------------------------------------------------------


def test_the_same_prices_are_stored_once(root, tmp_path):
    store = PlanStore(root, "alice")
    plans = [save(store, tmp_path, sheet_hash=c * 64) for c in "abc"]
    other = save(store, tmp_path, frozen=frozen(tmp_path, b"other", "f2"), frozen_sha256="c" * 64)
    inodes = {(p.data / "prices.parquet").stat().st_ino for p in plans}
    assert len(inodes) == 1 and (other.data / "prices.parquet").stat().st_ino not in inodes
    assert (tmp_path / "frozen" / "prices.parquet").stat().st_ino not in inodes  # never the file it came from
    theirs = save(PlanStore(root, "bob"), tmp_path)
    assert (theirs.data / "prices.parquet").stat().st_ino not in inodes  # one client's copy is its own


def test_a_disk_without_links_gets_copies(root, tmp_path, monkeypatch):
    def refused(*a, **kw):
        raise OSError("links are not supported")

    monkeypatch.setattr(os, "link", refused)
    store = PlanStore(root, None)
    plan = save(store, tmp_path)
    assert store.get(plan.plan_id).files == plan.files
    assert not [p for p in (store.base / "prices").iterdir() if p.name != ".lock"]  # no copy more than needed


def test_damaged_prices_are_not_given_to_the_next_plan(root, tmp_path):
    store = PlanStore(root, None)
    first = save(store, tmp_path)
    with (first.data / "prices.parquet").open("ab") as f:
        f.write(b"!")
    second = save(store, tmp_path, sheet_hash="c" * 64)
    assert (second.data / "prices.parquet").read_bytes() == b"prices"
    assert message(store.get, first.plan_id).startswith("[plan_changed]")
