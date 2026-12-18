"""macrt features are discoverable without GUI automation."""

from macrt.capabilities import inventory


def test_inventory_lists_traps_and_guest_api():
    data = inventory()
    assert {"cli_flags", "guest_api", "trap_count", "trap_names",
            "dispatchers", "searchable_interfaces", "debug_hooks"} <= data.keys()
    assert "GetLabel" in data["trap_names"]
    assert "IconDispatch" in data["dispatchers"]
    assert data["trap_count"] > 100
    assert "--dump-volume" in data["cli_flags"]
    assert "call" in data["apple_events"]
    assert "parse" in data["apple_events"]


def test_guest_can_call_get_label(qapp):
    from macrt.guest import Guest
    g = Guest()
    color = g.ptr(bytes(6))
    name = g.ptr(bytes(32))
    assert g("GetLabel", 1, color, name) == 0
    assert g.mem.read(name, 32)[1:10] == b"Project 2"
