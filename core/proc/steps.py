"""Programator procedures: step model + validation. No GUI, no Qt.

A procedure = a list of steps of three kinds:
    CommandStep   — a command on selected pumps (Op underneath)
    LoopStartStep — loop begin (repeat count)
    LoopEndStep   — loop end (pairs with the nearest open start)

Flat structure modeled after the AL-1000 Pumping Program (LP:ST/LP:nn):
simple pairing/nesting validation, simple execution via an index +
a counter stack. Max nesting depth: MAX_LOOP_DEPTH.

All user-facing strings here are plain English source strings — this
module is deliberately Qt-free (translated text belongs to the GUI
layer, which maps these where needed).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, auto

from core.pump.base import PumpCapabilities, norm_unit

MAX_LOOP_DEPTH = 3
MIN_LOOP_COUNT = 1
MAX_LOOP_COUNT = 999
MIN_WAIT_S = 0.1
MAX_WAIT_S = 99999.0


class ProcCmd(Enum):
    """Programator commands. A layer above Op — insulated from pump
    API changes; new commands are added here first."""
    START = auto()
    STOP = auto()
    PURGE = auto()
    SET_RATE = auto()
    SET_DIRECTION = auto()
    SET_TARGET_VOLUME = auto()
    SET_TARGET_TIME = auto()
    SET_DIAMETER = auto()
    SET_FORCE = auto()
    CLEAR_DISPENSED = auto()
    WAIT = auto()
    MEAS_START = auto()
    CAM_SNAP = auto()


@dataclass(frozen=True)
class CommandSpec:
    cmd: ProcCmd
    label: str               # text in the GUI palette/strip
    args: tuple[str, ...]   # argument names (order = GUI)
    caps_attr: str | None   # required capability (None = no requirement)
    needs_pumps: bool = True    # WAIT: False (pumps irrelevant)


PROC_COMMANDS: dict[ProcCmd, CommandSpec] = {
    ProcCmd.START: CommandSpec(ProcCmd.START, "Start pumps", (), None),
    ProcCmd.STOP: CommandSpec(ProcCmd.STOP, "Stop pumps", (), None),
    ProcCmd.PURGE: CommandSpec(
        ProcCmd.PURGE, "Purge", (), "purge"),
    ProcCmd.SET_RATE: CommandSpec(
        ProcCmd.SET_RATE, "Set rate", ("value", "unit"), None),
    ProcCmd.SET_DIRECTION: CommandSpec(
        ProcCmd.SET_DIRECTION, "Set direction", ("direction",),
        "directions"),
    ProcCmd.SET_TARGET_VOLUME: CommandSpec(
        ProcCmd.SET_TARGET_VOLUME, "Target: volume", ("volume", "unit"),
        "target_volume"),
    ProcCmd.SET_TARGET_TIME: CommandSpec(
        ProcCmd.SET_TARGET_TIME, "Target: time", ("seconds",),
        "target_time"),
    ProcCmd.SET_DIAMETER: CommandSpec(
        ProcCmd.SET_DIAMETER, "Set diameter", ("mm",),
        "diameter_setting"),
    ProcCmd.SET_FORCE: CommandSpec(
        ProcCmd.SET_FORCE, "Set force", ("percent",), "force_setting"),
    ProcCmd.CLEAR_DISPENSED: CommandSpec(
        ProcCmd.CLEAR_DISPENSED, "Reset counters", (),
        "dispensed_query"),
    ProcCmd.WAIT: CommandSpec(
        ProcCmd.WAIT, "Wait", ("seconds",), None, needs_pumps=False),
    ProcCmd.MEAS_START: CommandSpec(
        ProcCmd.MEAS_START, "Start measurement (IviumSoft)",
        ("file_path",), None, needs_pumps=False),
    ProcCmd.CAM_SNAP: CommandSpec(
        ProcCmd.CAM_SNAP, "Camera snapshot",
        ("camera", "directory", "basename"), None, needs_pumps=False),
}

class CondCmd(Enum):
    """Gate 'wait until' conditions. Read from PumpStatus (physics)."""
    STOPPED = auto()       # pump stopped (e.g. target reached)
    RUNNING = auto()       # pump running
    DISPENSED_GE = auto()  # dispensed >= value (common unit: mL)
    ALARM = auto()         # alarm active (e.g. stall)
    MEAS_RUNNING = auto()  # IviumSoft measurement in progress
    MEAS_FINISHED = auto()  # IviumSoft measurement finished


@dataclass(frozen=True)
class ConditionSpec:
    cmd: CondCmd
    label: str
    args: tuple[str, ...] = ()


CONDITIONS: dict[CondCmd, ConditionSpec] = {
    CondCmd.STOPPED: ConditionSpec(CondCmd.STOPPED, "pump stopped"),
    CondCmd.RUNNING: ConditionSpec(CondCmd.RUNNING, "pump running"),
    CondCmd.DISPENSED_GE: ConditionSpec(
        CondCmd.DISPENSED_GE, "dispensed >=", ("value", "unit")),
    CondCmd.ALARM: ConditionSpec(CondCmd.ALARM, "alarm active"),
    CondCmd.MEAS_RUNNING: ConditionSpec(CondCmd.MEAS_RUNNING,
                                        "measurement running"),
    CondCmd.MEAS_FINISHED: ConditionSpec(CondCmd.MEAS_FINISHED,
                                         "measurement finished"),
}

ON_TIMEOUT = ("error", "continue")


@dataclass
class ConditionStep:
    cond: CondCmd
    pump: int | None = None       # None = global condition (e.g. meas)
    args: dict = field(default_factory=dict)
    timeout_s: float = 60.0
    on_timeout: str = "error"


@dataclass
class CommandStep:
    cmd: ProcCmd
    pumps: tuple[int, ...] | None = None   # None = all session pumps
    args: dict = field(default_factory=dict)


@dataclass
class LoopStartStep:
    count: int = 2


@dataclass
class LoopEndStep:
    pass


Step = CommandStep | LoopStartStep | LoopEndStep | ConditionStep


def describe(step: Step) -> str:
    """Short step label (GUI strip, runner logs)."""
    match step:
        case LoopStartStep(count=c):
            return f"LOOP ×{c}"
        case LoopEndStep():
            return "END LOOP"
        case ConditionStep(cond=c, pump=p, args=a, timeout_s=t):
            spec = CONDITIONS[c]
            body = ""
            if c is CondCmd.DISPENSED_GE:
                body = f" {a.get('value')} {a.get('unit')}"
            tail = f"[pump {p}] " if p is not None else ""
            return (f"Wait until {spec.label}{body} {tail}"
                    f"(max {t:g} s)").replace("  ", " ")
        case CommandStep(cmd=cmd, pumps=p, args=a):
            spec = PROC_COMMANDS[cmd]
            body = ""
            if cmd is ProcCmd.SET_RATE:
                body = f"{a.get('value')} {a.get('unit')}"
            elif cmd is ProcCmd.SET_TARGET_VOLUME:
                body = f"{a.get('volume')} {a.get('unit')}"
            elif cmd is ProcCmd.SET_TARGET_TIME:
                body = f"{a.get('seconds')} s"
            elif cmd is ProcCmd.WAIT:
                body = f"{a.get('seconds')} s"
            elif cmd is ProcCmd.SET_DIAMETER:
                body = f"{a.get('mm')} mm"
            elif cmd is ProcCmd.SET_FORCE:
                body = f"{a.get('percent')}%"
            elif cmd is ProcCmd.SET_DIRECTION:
                body = str(a.get("direction"))
            elif cmd is ProcCmd.MEAS_START:
                body = str(a.get("file_path", ""))
            elif cmd is ProcCmd.CAM_SNAP:
                body = (f"{a.get('directory')}/{a.get('basename')} "
                        f"(cam {int(a.get('camera', 0))})")
            parts = [spec.label]
            if body:
                parts[0] += f": {body}"
            if spec.needs_pumps:
                who = "all" if p is None else \
                    ",".join(str(x) for x in p)
                parts.append(f"[{who}]")
            return " ".join(parts)


def validate(steps: list[Step],
             caps: dict[int, PumpCapabilities]) -> list[str]:
    """Validate a procedure before running. Returns a list of errors
    (empty = OK). caps: pid -> capabilities of the current session."""
    errors: list[str] = []
    stack: list[tuple[int, LoopStartStep]] = []   # (index, step)

    def selected(st: CommandStep) -> list[int]:
        return list(caps) if st.pumps is None else list(st.pumps)

    for i, step in enumerate(steps, start=1):
        pos = f"step {i}"
        match step:
            case LoopStartStep(count=c):
                if len(stack) >= MAX_LOOP_DEPTH:
                    errors.append(
                        f"{pos}: loops nested deeper than "
                        f"{MAX_LOOP_DEPTH}")
                if not MIN_LOOP_COUNT <= c <= MAX_LOOP_COUNT:
                    errors.append(
                        f"{pos}: loop count out of range "
                        f"{MIN_LOOP_COUNT}-{MAX_LOOP_COUNT}: {c}")
                stack.append((i, step))

            case LoopEndStep():
                if not stack:
                    errors.append(
                        f"{pos}: loop end without loop start")
                else:
                    stack.pop()
            case ConditionStep(cond=cond, pump=pid, args=a,
                               timeout_s=ts, on_timeout=ot):
                spec = CONDITIONS.get(cond)
                if spec is None:
                    errors.append(f"{pos}: unknown condition {cond}")
                    continue
                if pid is not None and pid not in caps:
                    errors.append(f"{pos}: pump {pid} not in "
                                  f"this session")
                    continue
                if pid is None and cond not in (CondCmd.MEAS_RUNNING,
                                                CondCmd.MEAS_FINISHED):
                    errors.append(
                        f"{pos}: condition {cond.name} requires a pump")
                    continue
                if cond is CondCmd.MEAS_RUNNING or \
                        cond is CondCmd.MEAS_FINISHED:
                    continue  # no args, no pump — clean
                if not MIN_WAIT_S <= ts <= MAX_WAIT_S:
                    errors.append(
                        f"{pos}: timeout out of range "
                        f"{MIN_WAIT_S}-{MAX_WAIT_S:g} s: {ts}")
                if ot not in ON_TIMEOUT:
                    errors.append(
                        f"{pos}: on_timeout must be one of "
                        f"{ON_TIMEOUT}: {ot!r}")
                if cond is CondCmd.DISPENSED_GE:
                    if not caps[pid].dispensed_query:
                        errors.append(
                            f"{pos}: pump {pid} does not report "
                            f"dispensed volume")
                    for name in spec.args:
                        if name not in a:
                            errors.append(
                                f"{pos}: condition missing argument "
                                f"'{name}'")
                    unit = norm_unit(a.get("unit", ""))
                    if "unit" in a and unit not in caps[pid].volume_units:
                        errors.append(
                            f"{pos}: unit {unit} not in volume units "
                            f"of the model (pump {pid})")
            case CommandStep(cmd=cmd):
                spec = PROC_COMMANDS.get(cmd)
                if spec is None:
                    errors.append(f"{pos}: unknown command {cmd}")
                    continue
                if cmd is ProcCmd.MEAS_START:
                    if not step.args.get("file_path"):
                        errors.append(f"{pos}: .imf file path required")
                    continue
                if cmd is ProcCmd.CAM_SNAP:
                    # NOTE: camera=0 is legal — presence checked with
                    # 'in', emptiness only for the string args
                    if "directory" not in step.args \
                            or not step.args["directory"]:
                        errors.append(
                            f"{pos}: camera snapshot missing "
                            f"'directory'")
                    if "basename" not in step.args \
                            or not step.args["basename"]:
                        errors.append(
                            f"{pos}: camera snapshot missing "
                            f"'basename'")
                    cam = step.args.get("camera", 0)
                    if not isinstance(cam, (int, float)) or cam < 0:
                        errors.append(
                            f"{pos}: camera index must be >= 0: "
                            f"{cam!r}")
                    continue
                if cmd is ProcCmd.WAIT:
                    secs = step.args.get("seconds")
                    if not isinstance(secs, (int, float)):
                        errors.append(f"{pos}: WAIT missing duration")
                    elif not MIN_WAIT_S <= secs <= MAX_WAIT_S:
                        errors.append(
                            f"{pos}: WAIT out of range "
                            f"{MIN_WAIT_S}-{MAX_WAIT_S:g} s: {secs}")
                    continue
                if spec.needs_pumps:
                    pids = selected(step)
                    if not pids:
                        errors.append(
                            f"{pos}: no pumps to run the command")
                    for pid in pids:
                        if pid not in caps:
                            errors.append(
                                f"{pos}: pump {pid} not in "
                                f"this session")
                        elif spec.caps_attr and \
                                not getattr(caps[pid], spec.caps_attr):
                            errors.append(
                                f"{pos}: pump {pid} does not support "
                                f"{spec.label.lower()}")
                # arguments
                for name in spec.args:
                    if name not in step.args:
                        errors.append(
                            f"{pos}: {spec.label} missing argument "
                            f"'{name}'")
                if errors and errors[-1].startswith(f"{pos}:"):
                    continue                     # skip the rest for step
                pid0 = selected(step)
                ref = caps[pid0[0]] if pid0 and pid0[0] in caps else None
                if cmd is ProcCmd.SET_RATE:
                    unit = norm_unit(step.args.get("unit", ""))
                    if ref and unit not in ref.rate_units:
                        errors.append(
                            f"{pos}: unit {unit} not in rate units "
                            f"of the model (pump {pid0[0]})")
                elif cmd is ProcCmd.SET_TARGET_VOLUME:
                    unit = norm_unit(step.args.get("unit", ""))
                    if ref and unit not in ref.volume_units:
                        errors.append(
                            f"{pos}: unit {unit} not in volume units "
                            f"of the model")
                elif cmd is ProcCmd.SET_DIRECTION:
                    d = step.args.get("direction")
                    if ref and d not in ref.directions:
                        errors.append(
                            f"{pos}: direction {d} not available "
                            f"(pump {pid0[0]})")
                elif cmd is ProcCmd.SET_DIAMETER:
                    mm = step.args.get("mm", 0)
                    if ref and not (ref.diameter_range[0]
                                    <= mm <= ref.diameter_range[1]):
                        errors.append(
                            f"{pos}: diameter {mm} out of range "
                            f"{ref.diameter_range[0]}-"
                            f"{ref.diameter_range[1]} mm")
                elif cmd is ProcCmd.SET_FORCE:
                    pct = step.args.get("percent", 0)
                    if ref and not (ref.force_range[0]
                                    <= pct <= ref.force_range[1]):
                        errors.append(
                            f"{pos}: force {pct}% out of range "
                            f"{ref.force_range[0]:g}-"
                            f"{ref.force_range[1]:g}%")
                elif cmd is ProcCmd.SET_TARGET_TIME:
                    if step.args.get("seconds", 0) <= 0:
                        errors.append(
                            f"{pos}: target time must be > 0")


    for _, step in stack:
        errors.append(f"loop ×{step.count} without end")
    return errors