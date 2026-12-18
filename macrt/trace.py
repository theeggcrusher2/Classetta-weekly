"""Trap recording and TraceSink replay parity.

Every trap the guest calls is recorded as a ``TrapEvent`` (the trap word,
the program counter, and a coarse kind) to a JSONL file.  A
:class:`TraceSink` holds the events from one run and can be compared
against another run's events, so regressions in trap handling are caught
without re-running the guest: run a title once, save its trace, then run
it again and compare the two sinks.  Any trap whose word, program counter
or kind differs is a regression.

This is deliberately coarse: it records *which* traps a program calls and
where, not the arguments and results of each call.  Capturing those would
require instrumenting every Toolbox and OS trap individually.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

from .m68k import dispatch


@dataclass
class TrapEvent:
    """One trap the guest called: the trap word, the program counter it
    was at, and a coarse kind (toolbox, os, patch, unimplemented)."""

    word: int
    pc: int
    kind: str


def _kind_of(word: int, patches: dict) -> str:
    key = dispatch.trap_key(word)
    if key in patches:
        return "patch"
    if not dispatch.assigned(key) and key not in patches:
        return "unimplemented"
    return "toolbox" if dispatch.is_toolbox(word) else "os"


class TraceRecorder:
    """Records the traps a process calls, in order, and saves them to a
    JSONL file (one JSON object per line)."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.events: list[TrapEvent] = []

    def add(self, word: int, pc: int, patches: dict) -> None:
        self.events.append(TrapEvent(word, pc, _kind_of(word, patches)))

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            "".join(json.dumps(asdict(e), separators=(",", ":")) + "\n" for e in self.events),
            encoding="utf-8",
        )


class TraceSink:
    """The trap events of one run, loaded from a recording or built live,
    comparable against another sink for replay parity."""

    def __init__(self, events: list[TrapEvent]):
        self.events = list(events)

    @classmethod
    def load(cls, path: str | Path) -> TraceSink:
        events = []
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                d = json.loads(line)
                events.append(TrapEvent(d["word"], d["pc"], d["kind"]))
        return cls(events)

    def compare(self, other: TraceSink) -> list[dict]:
        """Where this sink's events differ from another's: each entry has
        ``index`` and both events (or None when one run ended)."""
        diffs = []
        n = max(len(self.events), len(other.events))
        for i in range(n):
            a = self.events[i] if i < len(self.events) else None
            b = other.events[i] if i < len(other.events) else None
            if a is None or b is None or (a.word, a.pc, a.kind) != (b.word, b.pc, b.kind):
                diffs.append({"index": i, "this": asdict(a) if a else None,
                              "other": asdict(b) if b else None})
        return diffs

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, TraceSink):
            return NotImplemented
        return [(e.word, e.pc, e.kind) for e in self.events] == \
               [(e.word, e.pc, e.kind) for e in other.events]

    def __len__(self) -> int:
        return len(self.events)


__all__ = ["TrapEvent", "TraceRecorder", "TraceSink"]
