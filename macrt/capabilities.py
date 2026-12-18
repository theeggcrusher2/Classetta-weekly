"""Machine-readable inventory of macrt features.

``python -m macrt.capabilities`` prints JSON. The trap API in
``macrt.guest.Guest`` lets an agent call any implemented Toolbox routine
from Python with no CPU, mouse or screenshot.
"""

from __future__ import annotations

import json

from .m68k import dispatch, trapdefs
from .guest import Guest


def inventory() -> dict:
    return {
        "cli_flags": [
            "--list", "--view", "--filer", "--tree", "--trace-traps", "--system",
            "--inject", "--dump-volume", "--dump-all-volumes", "--app",
            "--memory", "--model", "--depth", "--no-sound", "--host",
            "--menubar", "--size", "--speed", "--row-bytes", "--classic-menus",
            "--rainbow", "--single", "--start-time",
            "--save-dir", "--import-saves", "--reset-preferences", "--prefs",
            "--mount", "--mount-ro", "--mount-rw", "--sidecar-style",
            "--trace-traps", "--record-traps",
        ],
        "guest_api": {
            "class": "macrt.guest.Guest",
            "call": 'g("TrapName", *args) -> result',
            "memory": ["ptr(data)", "handle(data)", "g.mem.read", "g.mem.w16",
                       "g.mem.w32", "g.mem.write"],
            "ui": ["window", "menu", "note_once", "write_event"],
            "run": "run(code_bytes) executes 68k code until completerror",
        },
        "trap_count": len(dispatch.IMPLEMENTATIONS),
        "trap_names": sorted(dispatch.IMPLEMENTATIONS),
        "dispatchers": sorted({entry[0] for entry in dispatch.DISPATCHERS.values()}),
        "searchable_interfaces": sorted(trapdefs.FUNCTIONS),
        "debug_hooks": [
            "Runner.run_until - monkeypatch for UC_HOOK_CODE/MEM_WRITE",
            "Runner.trace_traps - logs trap name and PC",
        ],
        "apple_events": {
            "dictionary_cli": "python -m macrt.ae_dictionary APP",
            "dictionary_api": "macrt.ae_dictionary.dictionaries(path)",
            "parse": "macrt.ae_dictionary.parse_aete(bytes)",
            "probe": "macrt.ae_remote.installed_handlers(guest)",
            "call": "macrt.ae_remote.call(guest, class, id, params)",
        },
        "documents": ["docs/running-apps.md", "docs/toolbox.md"],
    }


def main() -> None:
    print(json.dumps(inventory(), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
