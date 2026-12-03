"""Procedury Programatora: model kroków + walidacja. Bez GUI, bez Qt.

Procedura = lista kroków trzech rodzajów:
    CommandStep   — komenda na wybranych pompach (Op w głębi)
    LoopStartStep — początek pętli (count powtórzeń)
    LoopEndStep   — koniec pętli (paruje z najbliższym otwartym startem)

Struktura spłaszczona na wzór Pumping Program AL-1000 (LP:ST/LP:nn):
prosta walidacja parowania/zagnieżdżania, proste wykonanie przez
wskaźnik + stos liczników. Maks. zagnieżdżenie: MAX_LOOP_DEPTH.

Rejestr PROC_COMMANDS to otwarta struktura: nowa komenda = wpis
w rejestrze + handler w runnerze (core/proc/runner.py) + obsługa
w palecie GUI (ui/programator_window.py).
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
    """Komendy Programatora. Warstwa nad Op — odseparowana od zmian
    w API pomp; nowe komendy (np. warunkowe) dokłada się tutaj."""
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


@dataclass(frozen=True)
class CommandSpec:
    cmd: ProcCmd
    label: str               # tekst w palecie/listwie GUI
    args: tuple[str, ...]   # nazwy argumentów (kolejność = GUI)
    caps_attr: str | None   # wymagana capability (None = brak wymogu)
    needs_pumps: bool = True    # WAIT: False (pompy nieistotne)


PROC_COMMANDS: dict[ProcCmd, CommandSpec] = {
    ProcCmd.START: CommandSpec(ProcCmd.START, "Start pomp", (), None),
    ProcCmd.STOP: CommandSpec(ProcCmd.STOP, "Stop pomp", (), None),
    ProcCmd.PURGE: CommandSpec(
        ProcCmd.PURGE, "Purge", (), "purge"),
    ProcCmd.SET_RATE: CommandSpec(
        ProcCmd.SET_RATE, "Ustaw rate", ("value", "unit"), None),
    ProcCmd.SET_DIRECTION: CommandSpec(
        ProcCmd.SET_DIRECTION, "Ustaw kierunek", ("direction",),
        "directions"),
    ProcCmd.SET_TARGET_VOLUME: CommandSpec(
        ProcCmd.SET_TARGET_VOLUME, "Target: objętość", ("volume", "unit"),
        "target_volume"),
    ProcCmd.SET_TARGET_TIME: CommandSpec(
        ProcCmd.SET_TARGET_TIME, "Target: czas", ("seconds",),
        "target_time"),
    ProcCmd.SET_DIAMETER: CommandSpec(
        ProcCmd.SET_DIAMETER, "Ustaw średnicę", ("mm",),
        "diameter_setting"),
    ProcCmd.SET_FORCE: CommandSpec(
        ProcCmd.SET_FORCE, "Ustaw siłę", ("percent",), "force_setting"),
    ProcCmd.CLEAR_DISPENSED: CommandSpec(
        ProcCmd.CLEAR_DISPENSED, "Zeruj liczniki", (),
        "dispensed_query"),
    ProcCmd.WAIT: CommandSpec(
        ProcCmd.WAIT, "Czekaj", ("seconds",), None, needs_pumps=False),
    ProcCmd.MEAS_START: CommandSpec(
        ProcCmd.MEAS_START, "Start pomiaru (IviumSoft)", ("file_path",),
        None, needs_pumps=False),
}

class CondCmd(Enum):
    """Warunki bramek 'czekaj aż'. Odczytywane z PumpStatus (fizyka)."""
    STOPPED = auto()       # pompa zatrzymana (m.in. target osiągnięty)
    RUNNING = auto()       # pompa pracuje
    DISPENSED_GE = auto()  # dozowane >= value (wspólny mianownik: mL)
    ALARM = auto()         # alarm aktywny (np. stall)
    MEAS_RUNNING = auto()  # pomiar IviumSoft trwa
    MEAS_FINISHED = auto()  # pomiar IviumSoft zakończony


@dataclass(frozen=True)
class ConditionSpec:
    cmd: CondCmd
    label: str
    args: tuple[str, ...] = ()


CONDITIONS: dict[CondCmd, ConditionSpec] = {
    CondCmd.STOPPED: ConditionSpec(CondCmd.STOPPED, "pompa zatrzymana"),
    CondCmd.RUNNING: ConditionSpec(CondCmd.RUNNING, "pompa włączona"),
    CondCmd.DISPENSED_GE: ConditionSpec(
        CondCmd.DISPENSED_GE, "dozowane >=", ("value", "unit")),
    CondCmd.ALARM: ConditionSpec(CondCmd.ALARM, "alarm aktywny"),
    CondCmd.MEAS_RUNNING: ConditionSpec(CondCmd.MEAS_RUNNING,
                                        "pomiar rozpoczęty"),
    CondCmd.MEAS_FINISHED: ConditionSpec(CondCmd.MEAS_FINISHED,
                                         "pomiar zakończony"),
}

ON_TIMEOUT = ("error", "continue")


@dataclass
class ConditionStep:
    cond: CondCmd
    pump: int | None = None       # None = warunek globalny (np. pomiar)
    args: dict = field(default_factory=dict)
    timeout_s: float = 60.0
    on_timeout: str = "error"


@dataclass
class CommandStep:
    cmd: ProcCmd
    pumps: tuple[int, ...] | None = None   # None = wszystkie pompy sesji
    args: dict = field(default_factory=dict)


@dataclass
class LoopStartStep:
    count: int = 2


@dataclass
class LoopEndStep:
    pass


Step = CommandStep | LoopStartStep | LoopEndStep | ConditionStep


def describe(step: Step) -> str:
    """Krótka etykieta kroku (listwa GUI, logi runnera)."""
    match step:
        case LoopStartStep(count=c):
            return f"PĘTLA ×{c}"
        case LoopEndStep():
            return "KONIEC PĘTLI"
        case ConditionStep(cond=c, pump=p, args=a, timeout_s=t):
            spec = CONDITIONS[c]
            body = ""
            if c is CondCmd.DISPENSED_GE:
                body = f" {a.get('value')} {a.get('unit')}"
            tail = f"[pompa {p}] " if p is not None else ""
            return (f"Czekaj aż {spec.label}{body} {tail}"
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
            parts = [spec.label]
            if body:
                parts[0] += f": {body}"
            if spec.needs_pumps:
                who = "wszystkie" if p is None else \
                    ",".join(str(x) for x in p)
                parts.append(f"[{who}]")
            return " ".join(parts)


def validate(steps: list[Step],
             caps: dict[int, PumpCapabilities]) -> list[str]:
    """Walidacja procedury przed uruchomieniem. Zwraca listę błędów
    (pusta = OK). caps: pid -> capabilities pomp bieżącej sesji."""
    errors: list[str] = []
    stack: list[tuple[int, LoopStartStep]] = []   # (indeks, krok)

    def selected(st: CommandStep) -> list[int]:
        return list(caps) if st.pumps is None else list(st.pumps)

    for i, step in enumerate(steps, start=1):
        pos = f"krok {i}"
        match step:
            case LoopStartStep(count=c):
                if len(stack) >= MAX_LOOP_DEPTH:
                    errors.append(
                        f"{pos}: pętle zagnieżdżone głębiej niż "
                        f"{MAX_LOOP_DEPTH}")
                if not MIN_LOOP_COUNT <= c <= MAX_LOOP_COUNT:
                    errors.append(
                        f"{pos}: liczba powtórzeń poza zakresem "
                        f"{MIN_LOOP_COUNT}-{MAX_LOOP_COUNT}: {c}")
                stack.append((i, step))

            case LoopEndStep():
                if not stack:
                    errors.append(
                        f"{pos}: koniec pętli bez początku")
                else:
                    stack.pop()
            case ConditionStep(cond=cond, pump=pid, args=a,
                               timeout_s=ts, on_timeout=ot):
                spec = CONDITIONS.get(cond)
                if spec is None:
                    errors.append(f"{pos}: nieznany warunek {cond}")
                    continue
                if pid is not None and pid not in caps:
                    errors.append(f"{pos}: pompa {pid} nie istnieje "
                                  f"w sesji")
                    continue
                if pid is None and cond not in (CondCmd.MEAS_RUNNING,
                                                CondCmd.MEAS_FINISHED):
                    errors.append(f"{pos}: warunek {cond.name} wymaga pompy")
                    continue
                if cond is CondCmd.MEAS_RUNNING or \
                        cond is CondCmd.MEAS_FINISHED:
                    continue  # bez argumentów, bez pompy — czysto
                if not MIN_WAIT_S <= ts <= MAX_WAIT_S:
                    errors.append(
                        f"{pos}: timeout poza zakresem "
                        f"{MIN_WAIT_S}-{MAX_WAIT_S:g} s: {ts}")
                if ot not in ON_TIMEOUT:
                    errors.append(
                        f"{pos}: on_timeout musi być jednym z "
                        f"{ON_TIMEOUT}: {ot!r}")
                if cond is CondCmd.DISPENSED_GE:
                    if not caps[pid].dispensed_query:
                        errors.append(
                            f"{pos}: pompa {pid} nie raportuje objętości")
                    for name in spec.args:
                        if name not in a:
                            errors.append(
                                f"{pos}: warunek bez argumentu '{name}'")
                    unit = norm_unit(a.get("unit", ""))
                    if "unit" in a and unit not in caps[pid].volume_units:
                        errors.append(
                            f"{pos}: jednostka {unit} spoza listy "
                            f"objętości modelu (pompa {pid})")
            case CommandStep(cmd=cmd):
                spec = PROC_COMMANDS.get(cmd)
                if spec is None:
                    errors.append(f"{pos}: nieznana komenda {cmd}")
                    continue
                if cmd is ProcCmd.MEAS_START:
                    if not step.args.get("file_path"):
                        errors.append(f"{pos}: ścieżka pliku .imf wymagana")
                    continue
                if cmd is ProcCmd.WAIT:
                    secs = step.args.get("seconds")
                    if not isinstance(secs, (int, float)):
                        errors.append(f"{pos}: WAIT bez czasu")
                    elif not MIN_WAIT_S <= secs <= MAX_WAIT_S:
                        errors.append(
                            f"{pos}: WAIT poza zakresem "
                            f"{MIN_WAIT_S}-{MAX_WAIT_S:g} s: {secs}")
                    continue
                if spec.needs_pumps:
                    pids = selected(step)
                    if not pids:
                        errors.append(
                            f"{pos}: brak pomp do wykonania komendy")
                    for pid in pids:
                        if pid not in caps:
                            errors.append(
                                f"{pos}: pompa {pid} nie istnieje "
                                f"w sesji")
                        elif spec.caps_attr and \
                                not getattr(caps[pid], spec.caps_attr):
                            errors.append(
                                f"{pos}: pompa {pid} nie wspiera "
                                f"{spec.label.lower()}")
                # argumenty
                for name in spec.args:
                    if name not in step.args:
                        errors.append(
                            f"{pos}: {spec.label} bez argumentu "
                            f"'{name}'")
                if errors and errors[-1].startswith(f"{pos}:"):
                    continue                     # resztę pomiń dla kroku
                pid0 = selected(step)
                ref = caps[pid0[0]] if pid0 and pid0[0] in caps else None
                if cmd is ProcCmd.SET_RATE:
                    unit = norm_unit(step.args.get("unit", ""))
                    if ref and unit not in ref.rate_units:
                        errors.append(
                            f"{pos}: jednostka {unit} spoza listy "
                            f"modelu (pompa {pid0[0]})")
                elif cmd is ProcCmd.SET_TARGET_VOLUME:
                    unit = norm_unit(step.args.get("unit", ""))
                    if ref and unit not in ref.volume_units:
                        errors.append(
                            f"{pos}: jednostka {unit} spoza listy "
                            f"objętości modelu")
                elif cmd is ProcCmd.SET_DIRECTION:
                    d = step.args.get("direction")
                    if ref and d not in ref.directions:
                        errors.append(
                            f"{pos}: kierunek {d} niedostępny "
                            f"(pompa {pid0[0]})")
                elif cmd is ProcCmd.SET_DIAMETER:
                    mm = step.args.get("mm", 0)
                    if ref and not (ref.diameter_range[0]
                                    <= mm <= ref.diameter_range[1]):
                        errors.append(
                            f"{pos}: średnica {mm} poza zakresem "
                            f"{ref.diameter_range[0]}-"
                            f"{ref.diameter_range[1]} mm")
                elif cmd is ProcCmd.SET_FORCE:
                    pct = step.args.get("percent", 0)
                    if ref and not (ref.force_range[0]
                                    <= pct <= ref.force_range[1]):
                        errors.append(
                            f"{pos}: siła {pct}% poza zakresem "
                            f"{ref.force_range[0]:g}-"
                            f"{ref.force_range[1]:g}%")
                elif cmd is ProcCmd.SET_TARGET_TIME:
                    if step.args.get("seconds", 0) <= 0:
                        errors.append(f"{pos}: czas targetu musi być > 0")


    for _, step in stack:
        errors.append(f"pętla ×{step.count} bez końca")
    return errors