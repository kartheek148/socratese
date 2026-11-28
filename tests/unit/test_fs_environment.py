"""Real filesystem environment: parity with the simulator, confinement, isolation, cleanup."""

import gc
import json
import os
import random
from pathlib import Path

import pytest

from experience_engine.bench.dataset import DEFAULT_SEED, generate_split
from experience_engine.bench.environment import EnvironmentSpec, SimulatedEnvironment
from experience_engine.bench.fs_environment import (
    FS_ENVIRONMENT_VERSION,
    MAX_FILE_BYTES,
    EnvironmentSetupError,
    FsEnvironment,
)
from experience_engine.bench.session import (
    current_environment_version,
    environment_kind,
    new_session,
)
from experience_engine.bench.verifier import SimulationVerifier
from experience_engine.domain.benchmark import Split
from experience_engine.domain.outcome import OutcomeStatus, aggregate_status
from experience_engine.ports.tools import ToolNotAllowedError
from support import correct_pool_fix, first_task

TOOLS = ["list_files", "read_file", "set_json_value", "write_file"]
FILES = {
    "app/config.json": json.dumps({"a": {"b": 1, "c": "x"}, "n": 2}, indent=2),
    "infra/db.json": json.dumps({"max": 100}, indent=2),
    "logs/app.log": "INFO ok\nERROR boom\n",
    "notes/readme.txt": "héllo ✓\n",
}


def pair(files: dict[str, str] | None = None, tools: list[str] | None = None):  # type: ignore[no-untyped-def]
    spec = EnvironmentSpec(files=files or FILES)
    return SimulatedEnvironment(spec, tools or TOOLS), FsEnvironment(spec, tools or TOOLS)


def call_both(sim, fs, tool: str, **args):  # type: ignore[no-untyped-def]
    a, b = sim.tools.call(tool, args), fs.tools.call(tool, args)
    assert (a.ok, a.output) == (b.ok, b.output), (tool, args, a, b)
    return b


# ---- parity ---------------------------------------------------------------------------------
def test_the_same_calls_give_the_same_outputs_and_the_same_snapshot() -> None:
    sim, fs = pair()
    assert dict(sim.snapshot()) == dict(fs.snapshot()) == FILES
    call_both(sim, fs, "list_files")
    call_both(sim, fs, "read_file", path="logs/app.log")
    call_both(sim, fs, "read_file", path="notes/readme.txt")
    call_both(sim, fs, "set_json_value", path="app/config.json", key="a.b", value=42)
    call_both(sim, fs, "set_json_value", path="app/config.json", key="n", value="three")
    call_both(sim, fs, "write_file", path="logs/app.log", content="rewritten\n")
    assert dict(sim.snapshot()) == dict(fs.snapshot())
    assert json.loads(fs.snapshot()["app/config.json"])["a"]["b"] == 42


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("read_file", {"path": "missing.json"}),
        ("read_file", {"path": "../etc/passwd"}),
        ("read_file", {"path": "/etc/passwd"}),
        ("read_file", {"path": "app/../app/config.json"}),
        ("read_file", {"path": ""}),
        ("read_file", {"path": "  app/config.json  "}),  # the simulator strips the path
        ("read_file", {"path": "app"}),  # a directory is not a file
        ("read_file", {"path": 5}),
        ("read_file", {}),
        ("read_file", {"path": "app/config.json", "extra": 1}),
        ("set_json_value", {"path": "logs/app.log", "key": "a", "value": 1}),  # not JSON
        ("set_json_value", {"path": "app/config.json", "key": "a.zzz", "value": 1}),
        ("set_json_value", {"path": "app/config.json", "key": "a.b.c", "value": 1}),
        ("set_json_value", {"path": "app/config.json", "key": "n", "value": [1]}),
        ("set_json_value", {"path": "app/config.json", "key": "n", "value": True}),
        ("set_json_value", {"path": "nope.json", "key": "n", "value": 1}),
        ("write_file", {"path": "new.txt", "content": "x"}),  # only existing files
        ("write_file", {"path": "app/config.json"}),
        ("list_files", {"unexpected": 1}),
    ],
)
def test_failures_have_the_same_shape_in_both_environments(
    tool: str, args: dict[str, object]
) -> None:
    sim, fs = pair()
    call_both(sim, fs, tool, **args)
    assert dict(sim.snapshot()) == dict(fs.snapshot())  # and nothing changed


def test_tools_outside_the_allowlist_are_refused_in_both() -> None:
    sim, fs = pair(tools=["read_file"])
    for env in (sim, fs):
        with pytest.raises(ToolNotAllowedError):
            env.tools.call("write_file", {"path": "logs/app.log", "content": "x"})
        with pytest.raises(ToolNotAllowedError):
            env.tools.call("nope", {})
    assert [t.name for t in sim.tools.describe()] == [t.name for t in fs.tools.describe()]


def test_randomised_call_sequences_stay_in_lockstep() -> None:
    rng = random.Random(7)
    sim, fs = pair()
    paths = [*FILES, "missing", "../x", "app", "/abs"]
    keys = ["a.b", "a.c", "n", "a", "zz", "a.b.c"]
    values: list[object] = [1, 2.5, "s", True, False, [1], None]
    for _ in range(300):
        tool = rng.choice(["list_files", "read_file", "set_json_value", "write_file"])
        args: dict[str, object] = {}
        if tool != "list_files":
            args["path"] = rng.choice(paths)
        if tool == "set_json_value":
            args.update(key=rng.choice(keys), value=rng.choice(values))
        if tool == "write_file":
            args["content"] = rng.choice(["", "x", "é\n", json.dumps({"a": {"b": 1}})])
        call_both(sim, fs, tool, **args)
        assert dict(sim.snapshot()) == dict(fs.snapshot())


@pytest.mark.parametrize("family", ["pool", "timeout"])
def test_a_real_task_verifies_identically_in_both_environments(family: str) -> None:
    task = first_task(family, "sqlalchemy" if family == "pool" else "httpx")
    verifier = SimulationVerifier()
    seen = []
    for env in (
        SimulatedEnvironment(task.environment, task.task.allowed_tools),
        FsEnvironment(task.environment, task.task.allowed_tools),
    ):
        if family == "pool":
            for action in correct_pool_fix(task)[:-1]:
                assert isinstance(action, dict)
                assert env.tools.call(action["tool"], action["args"]).ok
        results = verifier.verify(task.task, env.snapshot())
        seen.append([(r.criterion_kind, r.role, r.passed, r.detail) for r in results])
        expected = OutcomeStatus.VERIFIED_SUCCESS if family == "pool" else OutcomeStatus.FAILURE
        assert aggregate_status(results) == expected
    assert seen[0] == seen[1]


def test_every_discovery_task_materialises_and_round_trips() -> None:
    for bench in generate_split(Split.DISCOVERY, DEFAULT_SEED):
        with FsEnvironment(bench.environment, bench.task.allowed_tools) as env:
            assert dict(env.snapshot()) == bench.environment.files


# ---- the files are real ----------------------------------------------------------------------
def test_files_exist_on_disk_with_private_permissions() -> None:
    env = FsEnvironment(EnvironmentSpec(files=FILES), TOOLS)
    root = env.directory
    assert root.is_dir() and (root.stat().st_mode & 0o777) == 0o700
    assert (root / "app" / "config.json").read_text() == FILES["app/config.json"]
    env.tools.call("set_json_value", {"path": "app/config.json", "key": "n", "value": 9})
    assert json.loads((root / "app" / "config.json").read_text())["n"] == 9  # a real write
    assert not [p for p in root.rglob(".ee-write-*")]  # the atomic-write temp files are gone
    assert FS_ENVIRONMENT_VERSION == "fs-env/1"


def test_writes_are_atomic_replacements_not_in_place_edits() -> None:
    env = FsEnvironment(EnvironmentSpec(files=FILES), TOOLS)
    target = env.directory / "logs" / "app.log"
    before = target.stat().st_ino
    env.tools.call("write_file", {"path": "logs/app.log", "content": "new\n"})
    assert target.read_text() == "new\n" and target.stat().st_ino != before


def test_sessions_are_isolated_from_each_other_and_cleaned_up() -> None:
    a = FsEnvironment(EnvironmentSpec(files=FILES), TOOLS)
    b = FsEnvironment(EnvironmentSpec(files=FILES), TOOLS)
    assert a.directory != b.directory
    a.tools.call("write_file", {"path": "logs/app.log", "content": "only a\n"})
    assert b.tools.call("read_file", {"path": "logs/app.log"}).output == FILES["logs/app.log"]
    da, db = a.directory, b.directory
    a.close()
    assert not da.exists() and db.exists()
    del b
    gc.collect()
    assert not db.exists()  # collected sessions leave nothing behind


def test_the_session_root_can_be_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EE_ENV_ROOT", str(tmp_path / "sandboxes"))
    env = FsEnvironment(EnvironmentSpec(files=FILES), TOOLS)
    assert env.directory.parent == tmp_path / "sandboxes"
    env.close()
    assert list((tmp_path / "sandboxes").iterdir()) == []


# ---- confinement -----------------------------------------------------------------------------
def test_a_planted_symlink_cannot_be_followed_out_of_the_session(tmp_path: Path) -> None:
    secret = tmp_path / "secret.json"
    secret.write_text(json.dumps({"k": "v"}))
    env = FsEnvironment(EnvironmentSpec(files=FILES), TOOLS)
    os.symlink(secret, env.directory / "app" / "link.json")
    os.symlink(tmp_path, env.directory / "escape")
    t = env.tools
    assert not t.call("read_file", {"path": "app/link.json"}).ok
    assert not t.call("set_json_value", {"path": "app/link.json", "key": "k", "value": 1}).ok
    assert not t.call("write_file", {"path": "app/link.json", "content": "pwn"}).ok
    assert not t.call("read_file", {"path": "escape/secret.json"}).ok
    assert json.loads(secret.read_text()) == {"k": "v"}  # untouched
    listing = t.call("list_files", {}).output.splitlines()
    assert "app/link.json" not in listing and not any(x.startswith("escape") for x in listing)
    assert "app/link.json" not in env.snapshot()


@pytest.mark.parametrize(
    "path",
    [
        "../x", "a/../../x", "/etc/passwd", "app\\config.json", "app/./config.json",
        "app//config.json", "app/config.json\x00.png", "a" * 500, ".ee-write-x", "~/x",
    ],
)  # fmt: skip
def test_hostile_paths_are_refused(path: str) -> None:
    env = FsEnvironment(EnvironmentSpec(files=FILES), TOOLS)
    for tool, extra in (
        ("read_file", {}),
        ("write_file", {"content": "x"}),
        ("set_json_value", {"key": "n", "value": 1}),
    ):
        res = env.tools.call(tool, {"path": path, **extra})
        assert not res.ok and res.output.startswith("no such file")


def test_size_and_encoding_limits_are_real() -> None:
    env = FsEnvironment(EnvironmentSpec(files=FILES), TOOLS)
    big = "x" * (MAX_FILE_BYTES + 1)
    assert env.tools.call("write_file", {"path": "logs/app.log", "content": big}).output == (
        "content too large"
    )
    (env.directory / "logs" / "app.log").write_bytes(b"\xff\xfe\x00bad")
    res = env.tools.call("read_file", {"path": "logs/app.log"})
    assert not res.ok and "UTF-8" in res.output
    assert "logs/app.log" in env.snapshot()  # the snapshot is still total (lossy decode)


@pytest.mark.parametrize(
    "files",
    [{"../escape": "x"}, {"/abs": "x"}, {"a/../b": "x"}, {".ee-write-x": "x"},
     {"big": "x" * (MAX_FILE_BYTES + 1)}, {f"f{i}": "x" for i in range(600)}],
)  # fmt: skip
def test_unsafe_task_environments_are_rejected_without_leaving_files(
    files: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EE_ENV_ROOT", str(tmp_path))
    with pytest.raises(EnvironmentSetupError):
        FsEnvironment(EnvironmentSpec(files=files), TOOLS)
    assert list(tmp_path.iterdir()) == []


# ---- selection -------------------------------------------------------------------------------
def test_the_simulator_is_the_default_and_fs_is_selected_explicitly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec = EnvironmentSpec(files=FILES)
    monkeypatch.delenv("EE_ENVIRONMENT", raising=False)
    assert environment_kind() == "sim" and current_environment_version() == "sim-env/1"
    assert isinstance(new_session(spec, TOOLS), SimulatedEnvironment)
    monkeypatch.setenv("EE_ENVIRONMENT", "fs")
    assert current_environment_version() == "fs-env/1"
    assert isinstance(new_session(spec, TOOLS), FsEnvironment)
    monkeypatch.setenv("EE_ENVIRONMENT", "docker")
    with pytest.raises(ValueError, match="EE_ENVIRONMENT"):
        new_session(spec, TOOLS)
