"""The PowerPC core's tick work: VBL tasks counting down and deferred
tasks waiting, read from the same low-memory queues the 68k core reads."""

from types import SimpleNamespace

from macrt.memory import RAM
from macrt.ppc.cpu import CPU
from macrt.toolbox import lowmem

SYSTEM = SimpleNamespace(mmu_32_bit=True, addr_mask=0xFFFFFFFF)


def _cpu():
    mem = RAM(SYSTEM, 0x20000)
    return CPU(mem), mem


def test_no_vbl_task_and_no_deferred_task_means_nothing_waits():
    cpu, _mem = _cpu()
    try:
        assert not cpu.vbl_counting()
        assert not cpu.deferred_waiting()
        assert not cpu._interrupted_at_ticks()
    finally:
        cpu.close()


def test_a_vbl_task_counting_down_is_seen():
    cpu, mem = _cpu()
    try:
        task = 0x10000
        mem.w32(lowmem.VBLQueue + 2, task)      # head of the queue
        mem.w32(task, 0)                        # next task: none
        mem.w16(task + 10, 0)                  # vblCount
        assert not cpu.vbl_counting()           # a task that isn't counting waits for nothing
        mem.w16(task + 10, 3)
        assert cpu.vbl_counting()
        assert cpu._interrupted_at_ticks()
    finally:
        cpu.close()


def test_a_deferred_task_waiting_is_seen():
    cpu, mem = _cpu()
    try:
        mem.w32(lowmem.DTQueue + 2, 0x10000)
        assert cpu.deferred_waiting()
        assert cpu._interrupted_at_ticks()
    finally:
        cpu.close()
