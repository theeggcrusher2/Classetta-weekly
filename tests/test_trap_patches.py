"""Trap-patch provenance (ROMAW-style): who installed each trap patch,
the address it replaced, and whether it outlives the application."""

from macrt import guest
from macrt.m68k.glue_os import trap_address, _trap_key
from macrt.m68k.dispatch import trap_key, trap_name
from macrt.toolbox.system import TrapPatch

# toolbox trap $A880 with the new (bit-9) table: num 0x80, new, toolbox
PATCH_KEY = _trap_key(0x80, True, True)
OTHER_KEY = _trap_key(0x81, True, True)


def stub(g, key):
    return g.machine.stub_for(key)


def test_set_trap_address_records_provenance(qapp):
    g = guest.Guest()
    stub_addr = stub(g, PATCH_KEY)
    assert g("SetTrapAddress", 0x4000, 0x80, True, True) is None
    patch = g.patches[PATCH_KEY]
    assert isinstance(patch, TrapPatch)
    assert patch.addr == 0x4000
    assert patch.owner == "Test App"
    assert patch.prev is None               # replaced the stub: no previous link
    assert patch.permanent is False
    assert g("GetTrapAddress", 0x80, True, True) == 0x4000
    assert trap_address(g, PATCH_KEY) == 0x4000


def test_set_trap_address_replaces_and_chains_prev(qapp):
    g = guest.Guest()
    g("SetTrapAddress", 0x4000, 0x80, True, True)
    first = g.patches[PATCH_KEY]
    g("SetTrapAddress", 0x5000, 0x80, True, True)
    second = g.patches[PATCH_KEY]
    assert second.addr == 0x5000
    assert second.prev == 0x4000            # chained to the earlier patch
    assert second.owner == "Test App"


def test_set_trap_address_to_stub_removes_the_patch(qapp):
    g = guest.Guest()
    g("SetTrapAddress", 0x4000, 0x80, True, True)
    assert PATCH_KEY in g.patches
    g("SetTrapAddress", stub(g, PATCH_KEY), 0x80, True, True)
    assert PATCH_KEY not in g.patches
    assert g("GetTrapAddress", 0x80, True, True) == stub(g, PATCH_KEY)


def test_unpatched_trap_answers_its_stub(qapp):
    g = guest.Guest()
    assert g("GetTrapAddress", 0x81, True, True) == stub(g, OTHER_KEY)
    assert OTHER_KEY not in g.patches


def test_per_process_patches_do_not_leak_to_init_patches(qapp):
    g = guest.Guest()
    g("SetTrapAddress", 0x4000, 0x80, True, True)
    assert PATCH_KEY in g.patches
    assert PATCH_KEY not in g.system.init_patches
    # a fresh guest (a new application) starts from init_patches only
    g2 = guest.Guest()
    assert PATCH_KEY not in g2.patches


def test_trap_key_and_name(qapp):
    assert trap_key(0xA880) == PATCH_KEY
    assert trap_name(PATCH_KEY) == trap_name(0xA880)
