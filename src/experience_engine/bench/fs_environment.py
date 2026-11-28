"""Real filesystem environment: one fresh, private directory per session, real file I/O.

Same typed, allow-listed tool contract as the simulated environment (`bench/environment.py`), so
results are comparable across the two; what changes is that every tool call touches an actual
directory tree: real path resolution and confinement (no absolute paths, traversal, symlink
escape), real reads and atomic replace-writes, real size limits and encodings, and a snapshot
read back from disk. Nothing here executes a process, a shell or model-generated code, and no
network is touched: the tools can only list, read, set a JSON scalar and overwrite an existing
text file inside the session's own directory.

Sessions are isolated (mode 0700 temp directory per session, removed when the session is closed
or garbage collected). Behavioural parity with the simulator is a tested property
(`tests/unit/test_fs_environment.py`): the same tool-call sequence yields the same tool outputs
and the same snapshot in both environments.
"""

import json
import os
import shutil
import tempfile
import weakref
from collections.abc import Mapping
from pathlib import Path, PurePosixPath

from pydantic import ValidationError

from experience_engine.bench.environment import (
    _TOOLS,
    EnvironmentSpec,
    _PathArgs,
    _SetJsonArgs,
    _WriteArgs,
    get_dotted,
)
from experience_engine.ports.tools import ToolGateway, ToolNotAllowedError, ToolResult, ToolSpec

FS_ENVIRONMENT_VERSION = "fs-env/1"
ENV_ROOT_VAR = "EE_ENV_ROOT"
MAX_FILE_BYTES = 1_048_576
MAX_FILES = 512
MAX_PATH_CHARS = 240


class EnvironmentSetupError(ValueError):
    """The task's initial files cannot be materialised safely (a bug in the task, not the agent)."""


def _relative(path: str) -> PurePosixPath | None:
    """A clean relative POSIX path, or None. Mirrors the simulator's `_safe_path` rules."""
    norm = path.strip()
    if (
        not norm
        or norm.startswith("/")
        or "\x00" in norm
        or "\\" in norm
        or len(norm) > MAX_PATH_CHARS
    ):
        return None
    parts = norm.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return None
    return PurePosixPath(*parts)


class FsToolGateway(ToolGateway):
    def __init__(self, root: Path, allowed_tools: list[str]):
        self._root = root.resolve(strict=True)
        self._allowed = [t for t in allowed_tools if t in _TOOLS]

    def describe(self) -> list[ToolSpec]:
        return [
            ToolSpec(name=n, description=_TOOLS[n][1], args=_TOOLS[n][2]) for n in self._allowed
        ]

    # ---- confinement ----------------------------------------------------------------------
    def _existing_file(self, path: str) -> Path | None:
        """The real path of an existing regular file inside the session directory, else None."""
        rel = _relative(path)
        if rel is None:
            return None
        candidate = self._root.joinpath(*rel.parts)
        try:
            if candidate.is_symlink() or not candidate.is_file():
                return None
            resolved = candidate.resolve(strict=True)
        except OSError:
            return None
        return resolved if resolved.is_relative_to(self._root) else None

    def _walk(self) -> list[str]:
        out: list[str] = []
        for dirpath, dirnames, filenames in os.walk(self._root, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if not (Path(dirpath) / d).is_symlink())
            for name in sorted(filenames):
                p = Path(dirpath) / name
                if not p.is_symlink() and p.is_file():
                    out.append(p.relative_to(self._root).as_posix())
        return sorted(out)

    @staticmethod
    def _atomic_write(target: Path, data: bytes) -> None:
        fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".ee-write-")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, target)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    @staticmethod
    def _read_text(path: Path) -> tuple[str | None, str | None]:
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                return None, "file too large"
            return path.read_text(encoding="utf-8"), None
        except UnicodeDecodeError:
            return None, "file is not valid UTF-8 text"
        except OSError:
            return None, "file could not be read"

    # ---- tools ----------------------------------------------------------------------------
    def call(self, tool: str, args: Mapping[str, object]) -> ToolResult:
        if tool not in self._allowed:
            raise ToolNotAllowedError(f"tool '{tool[:60]}' is not allowed for this task")
        model, _, _ = _TOOLS[tool]
        try:
            parsed = model.model_validate(dict(args))
        except ValidationError as exc:
            return ToolResult(ok=False, output=f"invalid arguments: {exc.error_count()} error(s)")
        if tool == "list_files":
            return ToolResult(ok=True, output="\n".join(self._walk()))
        assert isinstance(parsed, _PathArgs | _SetJsonArgs | _WriteArgs)
        real = self._existing_file(parsed.path)
        if real is None:
            return ToolResult(ok=False, output=f"no such file: {parsed.path[:100]}")
        if isinstance(parsed, _PathArgs):
            text, err = self._read_text(real)
            return (
                ToolResult(ok=True, output=text)
                if text is not None
                else ToolResult(ok=False, output=err or "file could not be read")
            )
        if isinstance(parsed, _WriteArgs):
            data = parsed.content.encode("utf-8")
            if len(data) > MAX_FILE_BYTES:
                return ToolResult(ok=False, output="content too large")
            self._atomic_write(real, data)
            return ToolResult(ok=True, output="written")
        return self._set_json(real, parsed)

    def _set_json(self, real: Path, args: _SetJsonArgs) -> ToolResult:
        text, _ = self._read_text(real)
        try:
            doc = json.loads(text) if text is not None else None
        except json.JSONDecodeError:
            return ToolResult(ok=False, output="file is not valid JSON")
        if text is None:
            return ToolResult(ok=False, output="file is not valid JSON")
        parent_key, _, leaf = args.key.rpartition(".")
        parent = doc
        if parent_key:
            found, parent = get_dotted(doc, parent_key)
            if not found:
                return ToolResult(ok=False, output=f"key not found: {args.key}")
        if not isinstance(parent, dict) or leaf not in parent:
            return ToolResult(ok=False, output=f"key not found: {args.key}")
        parent[leaf] = args.value
        self._atomic_write(real, json.dumps(doc, indent=2).encode("utf-8"))
        return ToolResult(ok=True, output=f"set {args.key} = {json.dumps(args.value)}")

    def snapshot(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for rel in self._walk():
            path = self._root.joinpath(*rel.split("/"))
            try:
                out[rel] = path.read_bytes()[: MAX_FILE_BYTES * 2].decode("utf-8", errors="replace")
            except OSError:
                continue
        return out


def _materialise(root: Path, files: Mapping[str, str]) -> None:
    if len(files) > MAX_FILES:
        raise EnvironmentSetupError(f"too many files ({len(files)} > {MAX_FILES})")
    for name, content in files.items():
        rel = _relative(name)
        if rel is None or rel.parts[0].startswith(".ee-"):
            raise EnvironmentSetupError(f"unsafe file path in task environment: {name[:80]!r}")
        data = content.encode("utf-8")
        if len(data) > MAX_FILE_BYTES:
            raise EnvironmentSetupError(f"file too large in task environment: {name[:80]!r}")
        target = root.joinpath(*rel.parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


class FsEnvironment:
    """One fresh, isolated directory per run; nothing is shared between sessions."""

    version = FS_ENVIRONMENT_VERSION

    def __init__(self, spec: EnvironmentSpec, allowed_tools: list[str], root: Path | None = None):
        base = root or (Path(os.environ[ENV_ROOT_VAR]) if os.environ.get(ENV_ROOT_VAR) else None)
        if base is not None:
            base.mkdir(parents=True, exist_ok=True)
        self._dir = Path(tempfile.mkdtemp(prefix="ee-env-", dir=base))
        self._finalizer = weakref.finalize(self, shutil.rmtree, str(self._dir), True)
        try:
            self._dir.chmod(0o700)
            _materialise(self._dir, spec.files)
            self._gateway = FsToolGateway(self._dir, allowed_tools)
        except BaseException:
            self._finalizer()
            raise

    @property
    def tools(self) -> ToolGateway:
        return self._gateway

    @property
    def directory(self) -> Path:
        return self._dir

    def snapshot(self) -> Mapping[str, str]:
        return self._gateway.snapshot()

    def close(self) -> None:
        self._finalizer()

    def __enter__(self) -> "FsEnvironment":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
