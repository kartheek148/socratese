"""Environment selection for benchmark and evaluation sessions.

The simulator (`sim-env/1`, in-memory) stays the default so every earlier milestone and stored
baseline is reproduced unchanged; `EE_ENVIRONMENT=fs` selects the real filesystem environment
(`fs-env/1`). The environment version is part of every recorded run and of baseline-cache keys, so
results from the two environments can never be mixed.
"""

import os

from experience_engine.bench.environment import (
    ENVIRONMENT_VERSION,
    EnvironmentSpec,
    SimulatedEnvironment,
)
from experience_engine.bench.fs_environment import FS_ENVIRONMENT_VERSION, FsEnvironment
from experience_engine.ports.tools import EnvironmentSession

ENVIRONMENT_VAR = "EE_ENVIRONMENT"
KINDS = {"sim": ENVIRONMENT_VERSION, "fs": FS_ENVIRONMENT_VERSION}


def environment_kind() -> str:
    kind = os.environ.get(ENVIRONMENT_VAR, "sim").strip().lower() or "sim"
    if kind not in KINDS:
        raise ValueError(f"{ENVIRONMENT_VAR} must be one of {sorted(KINDS)}, got {kind!r}")
    return kind


def current_environment_version() -> str:
    return KINDS[environment_kind()]


def new_session(spec: EnvironmentSpec, allowed_tools: list[str]) -> EnvironmentSession:
    """A fresh isolated session of the selected environment."""
    if environment_kind() == "fs":
        return FsEnvironment(spec, allowed_tools)
    return SimulatedEnvironment(spec, allowed_tools)
