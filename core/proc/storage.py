"""Persystencja procedur Programatora: JSON, schemat wersjonowany.

Plik: {"version": 1, "steps": [ {"kind": ...}, ... ]}
Rodzaje kroków: command | loop_start | loop_end | condition.
Zapis atomowy (tmp+replace); odczyt strict: nieznany identyfikator
komendy/warunku/kind = błąd (plik "z przyszłości" nie wykona się
po cichu). Walidacji logicznej wobec caps NIE robi storage — robi
ją Programator przy Run (plik z innego stanowiska wczytuje się
do edycji, komunikaty wylecą z walidatora).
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
    """Błąd zapisu/odczytu procedury (opisywalny dla GUI)."""


def save_procedure(steps: list, path: Path | str) -> None:
    """Zapisz procedurę (atomowo). Ścieżka bez .proc.json -> dopisana."""
    path = _with_suffix(Path(path))
    data = {"version": SCHEMA_VERSION, "steps": [_dump(s) for s in steps]}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                       "utf-8")
        tmp.replace(path)
    except OSError as e:
        raise ProcStorageError(f"zapis {path}: {e}") from e


def load_procedure(path: Path | str) -> list:
    """Wczytaj procedurę; strict na kind/cmd/cond, wersja sprawdzana."""
    path = Path(path)
    if not path.exists() and not path.name.endswith(PROC_SUFFIX):
        path = _with_suffix(path)
    try:
        raw = json.loads(path.read_text("utf-8"))
    except FileNotFoundError as e:
        raise ProcStorageError(f"brak pliku: {path}") from e
    except (OSError, ValueError) as e:
        raise ProcStorageError(f"odczyt {path}: {e}") from e
    if not isinstance(raw, dict) or "steps" not in raw:
        raise ProcStorageError(f"{path}: brak pola 'steps'")
    version = raw.get("version")
    if version != SCHEMA_VERSION:
        raise ProcStorageError(
            f"{path}: wersja schematu {version} != {SCHEMA_VERSION}")
    steps = []
    for i, item in enumerate(raw["steps"], start=1):
        try:
            steps.append(_load(item))
        except ProcStorageError as e:
            raise ProcStorageError(f"krok {i} w {path}: {e}") from e
    return steps


# ------------------------------------------------------------ (de)serializacja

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
    raise ProcStorageError(f"nieznany typ kroku: {type(step).__name__}")


def _load(item: dict):
    if not isinstance(item, dict) or "kind" not in item:
        raise ProcStorageError("brak pola 'kind'")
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
                f"nieznana komenda {item['cmd']!r}") from e
        pumps = item.get("pumps")
        return CommandStep(cmd, tuple(pumps) if pumps is not None
                           else None, dict(item.get("args") or {}))
    if kind == "condition":
        try:
            cond = CondCmd[item["cond"]]
        except KeyError as e:
            raise ProcStorageError(
                f"nieznany warunek {item['cond']!r}") from e
        pump = item.get("pump")  # None legalny (warunki MEAS)
        if pump is not None:
            pump = int(pump)
        return ConditionStep(
            cond, pump,
            dict(item.get("args") or {}),
            timeout_s=float(item.get("timeout_s", 60.0)),
            on_timeout=item.get("on_timeout", "error"))
    raise ProcStorageError(f"nieznany rodzaj kroku {kind!r}")

def _with_suffix(path: Path) -> Path:
    """Dopisz .proc.json, jeśli go (całego) brak — poprawnie dla
    dwuczłonowych sufiksów: demo.proc.json ma suffix '.json', ale
    NIE jest plikiem procedury z naszego sufiksem... a 'demo'/'noext'
    dostają pełny sufiks. Bez podwajania."""
    if path.name.endswith(PROC_SUFFIX):
        return path
    return path.with_name(path.name + PROC_SUFFIX)