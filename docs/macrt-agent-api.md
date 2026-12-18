# Driving macrt without a mouse

Run `python -m macrt.capabilities` for a JSON inventory of CLI flags,
implemented traps, dispatchers and the guest API.

## Call Toolbox traps directly

```python
from macrt.guest import Guest

g = Guest()
color = g.ptr(bytes(6))
name = g.ptr(bytes(32))
assert g("GetLabel", 1, color, name) == 0
assert g.mem.read(name, 32)[1:10] == b"Project 2"
```

`Guest.__call__(trap_name, *args)` passes arguments through the same
signature tables the 68K dispatcher uses. `g.mem` is the emulator memory;
`g.ptr`/`g.handle` allocate and initialise buffers. No video output is
needed.

## Apple Events

```sh
python -m macrt.ae_dictionary App.bin    # suites, events, classes, enums as JSON
```

`macrt.ae_dictionary.parse_aete` reads an `aete` resource; `dictionaries(path)`
returns all dictionaries in an application. `macrt.ae_remote` exposes the
event codes an application has handlers for and calls them:

```python
from macrt.guest import Guest
from macrt.ae_remote import call, installed_handlers

g = Guest()
print(installed_handlers(g))
err, reply = call(g, "misc", "dosc", {"----": ("TEXT", b"hello")})
```

No script editor, GUI or mouse is involved.

## Inspect running applications programmatically

Monkeypatch `macrt.m68k.runtime.Runner.run_until` to install Unicorn hooks
(`UC_HOOK_CODE`, `UC_HOOK_MEM_WRITE`) and log trap PCs or memory writes.
The trap log from `--trace-traps` is also plain text on stderr.

Launch options for headless runs: `--no-sound`, `--app NAME`, `--inject`,
`--dump-volume`, `--dump-all-volumes`, `--trace-traps`.
