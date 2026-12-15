"""Procedure persistence for the Programator: JSON, versioned schema.

File: {"version": 1, "steps": [ {"kind": ...}, ... ]}
Step kinds: command | loop_start | loop_end | condition.
Atomic write (tmp+replace); strict read: an unknown command/
condition/kind identifier = error (a file "from the future" will
not execute silently). Logical validation against caps is NOT done
here — the Programator does it on Run (a file from another station
loads for editing; the messages come from the validator).
"""

from __future__ import annotations

import json
from pathlib import Path

from core.proc.steps import (
    CommandStep, CondCmd, ConditionStep, LoopEndStep, LoopStartStep,
    ProcCmd, PROC_COMMANDS, CONDITIONS,
)

SCHEMA_VERSION = 1
from core.paths import app_dir

PROC_DIR = app_dir() / "procedures"
PROC_SUFFIX = ".proc.json"

_KINDS = ("command", "loop_start", "loop_end", "condition")


class ProcStorageError(Exception):
    """Procedure save/load error (describable for the GUI)."""


def save_procedure(steps: list, path: Path | str) -> None:
    """Save a procedure (atomically). Path without .proc.json ->
    suffix appended."""
    path = _with_suffix(Path(path))
    data = {"version": SCHEMA_VERSION, "steps": [_dump(s) for s in steps]}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                       "utf-8")
        tmp.replace(path)
    except OSError as e:
        raise ProcStorageError(f"write {path}: {e}") from e


def load_procedure(path: Path | str) -> list:
    """Load a procedure; strict on kind/cmd/cond, version checked."""
    path = Path(path)
    if not path.exists() and not path.name.endswith(PROC_SUFFIX):
        path = _with_suffix(path)
    try:
        raw = json.loads(path.read_text("utf-8"))
    except FileNotFoundError as e:
        raise ProcStorageError(f"no such file: {path}") from e
    except (OSError, ValueError) as e:
        raise ProcStorageError(f"read {path}: {e}") from e
    if not isinstance(raw, dict) or "steps" not in raw:
        raise ProcStorageError(f"{path}: missing 'steps' field")
    version = raw.get("version")
    if version != SCHEMA_VERSION:
        raise ProcStorageError(
            f"{path}: schema version {version} != {SCHEMA_VERSION}")
    steps = []
    for i, item in enumerate(raw["steps"], start=1):
        try:
            steps.append(_load(item))
        except ProcStorageError as e:
            raise ProcStorageError(f"step {i} in {path}: {e}") from e
    return steps


# ------------------------------------------------------ (de)serialization

def _dump(step) -> dict:
    match step:
        case LoopStartStep(count=c):
            return {"kind": "loop_start", "count": c}
        case LoopEndStep():
            return {"kind": "loop_end"}
        case ConditionStep(cond=cond, pump=p, args=a, timeout_s=ts,
                          on_timeout=ot):
            return {"kind": "condition", "cond": cond.name,
                    "pump": p, "args": a, "timeout_s": ts,
                    "on_timeout": ot}
        case CommandStep(cmd=cmd, pumps=p, args=a):
            return {"kind": "command", "cmd": cmd.name,
                    "pumps": list(p) if p is not None else None,
                    "args": a}
    raise ProcStorageError(f"unknown step type: {type(step).__name__}")


def _load(item: dict):
    if not isinstance(item, dict) or "kind" not in item:
        raise ProcStorageError("missing 'kind' field")
    kind = item["kind"]
    if kind == "loop_start":
        return LoopStartStep(int(item["count"]))
    if kind == "loop_end":
        return LoopEndStep()
    if kind == "command":
        try:
            cmd = ProcCmd[item["cmd"]]
        except KeyError as e:
            raise ProcStorageError(
                f"unknown command {item['cmd']!r}") from e
        pumps = item.get("pumps")
        return CommandStep(cmd, tuple(pumps) if pumps is not None
                           else None, dict(item.get("args") or {}))
    if kind == "condition":
        try:
            cond = CondCmd[item["cond"]]
        except KeyError as e:
            raise ProcStorageError(
                f"unknown condition {item['cond']!r}") from e
        pump = item.get("pump")  # None is legal (MEAS conditions)
        if pump is not None:
            pump = int(pump)
        return ConditionStep(
            cond, pump,
            dict(item.get("args") or {}),
            timeout_s=float(item.get("timeout_s", 60.0)),
            on_timeout=item.get("on_timeout", "error"))
    raise ProcStorageError(f"unknown step kind {kind!r}")


def _with_suffix(path: Path) -> Path:
    """Append .proc.json if the (whole) suffix is missing — correct
    for two-part suffixes: demo.proc.json has suffix '.json' but it
    is NOT a procedure file of ours... while 'demo'/'noext' get the
    full suffix. No doubling."""
    if path.name.endswith(PROC_SUFFIX):
        return path
    return path.with_name(path.name + PROC_SUFFIX)