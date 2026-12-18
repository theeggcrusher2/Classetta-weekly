"""Trap recording and TraceSink replay parity (macrt.trace): every trap the
guest calls is recorded (word, program counter, kind) to JSONL, and two
recordings can be compared for regressions in trap handling."""

import json
from pathlib import Path

import pytest

from macrt.m68k import dispatch
from macrt.trace import TrapEvent, TraceRecorder, TraceSink, _kind_of


def test_trap_event_round_trips_through_jsonl():
    events = [TrapEvent(0xA146, 0x1033F6, "toolbox"),
              TrapEvent(0xA047, 0x1033FA, "patch"),
              TrapEvent(0xA89F, 0x200000, "unimplemented")]
    sink = TraceSink(events)
    assert len(sink) == 3
    assert sink == TraceSink(events)
    assert sink != TraceSink([TrapEvent(0xA146, 0x1033F6, "toolbox")])


def test_sink_compare_reports_divergence(tmp_path):
    a = TraceSink([TrapEvent(0xA146, 0x1000, "toolbox"),
                   TrapEvent(0xA000, 0x1004, "os")])
    b = TraceSink([TrapEvent(0xA146, 0x1000, "toolbox"),
                   TrapEvent(0xA001, 0x1004, "os")])          # different word
    c = TraceSink([TrapEvent(0xA146, 0x1000, "toolbox")])       # shorter
    diffs = a.compare(b)
    assert len(diffs) == 1 and diffs[0]["index"] == 1
    assert diffs[0]["this"]["word"] == 0xA000 and diffs[0]["other"]["word"] == 0xA001
    diffs = a.compare(c)
    assert len(diffs) == 1 and diffs[0]["index"] == 1
    assert diffs[0]["this"] is not None and diffs[0]["other"] is None


def test_recorder_saves_and_reloads(tmp_path):
    path = tmp_path / "traps.jsonl"
    rec = TraceRecorder(path)
    rec.add(0xA146, 0x1000, {})          # GetTrapAddress: OS trap
    rec.add(0xA880, 0x1004, {})          # a toolbox trap
    rec.save()
    lines = path.read_text().splitlines()
    assert json.loads(lines[0]) == {"word": 0xA146, "pc": 0x1000, "kind": "os"}
    assert json.loads(lines[1]) == {"word": 0xA880, "pc": 0x1004, "kind": "toolbox"}
    sink = TraceSink.load(path)
    assert len(sink) == 2
    assert sink.events[0].kind == "os" and sink.events[1].kind == "toolbox"


def test_kind_of_toolbox_os_patch_unimplemented():
    patches = {}
    assert _kind_of(0xA146, patches) == "os"            # GetTrapAddress, an OS trap
    assert _kind_of(0xA880, patches) == "toolbox"       # a toolbox trap
    assert _kind_of(0xA824, patches) == "unimplemented" # unassigned trap word
    patches[dispatch.trap_key(0xA146)] = 0x4000         # patched GetTrapAddress
    assert _kind_of(0xA146, patches) == "patch"
    patches[dispatch.trap_key(0xA9A0)] = 0x5000         # patched GetResource
    assert _kind_of(0xA9A0, patches) == "patch"


def test_runner_records_through_its_recorder():
    from macrt.m68k.runtime import Runner

    class Recorder:
        def __init__(self):
            self.events = []
        def add(self, word, pc, patches):
            self.events.append((word, pc))

    class Fake:
        def __init__(self, recorder, patches):
            self.recorder = recorder
            self.patches = patches

    rec = Recorder()
    r = Fake(rec, {})
    Runner._record(r, 0xA146, 0x1234)
    Runner._record(r, 0xA89F, 0x5678)
    assert rec.events == [(0xA146, 0x1234), (0xA89F, 0x5678)]
    r.recorder = None
    Runner._record(r, 0xA146, 0x1234)                 # no recorder: nothing recorded
    assert rec.events == [(0xA146, 0x1234), (0xA89F, 0x5678)]
