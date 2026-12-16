# macrt to-do list

Gaps found while running real-world software under macrt, each with a
test sample. Samples are referenced by archive/file name; the binaries
themselves are third-party and are not committed here.

## Fixed

- [x] **A stray `Joy!peff` in 68k code was taken for a PEF fragment.**
  Scanning a fork for the first magic hit BBEdit Lite 4.6's data-fork
  stray at offset 19797, whose garbage header named 47128 sections and
  a terabyte span. `find_pef_container()` now validates architecture,
  format, section bounds and import tables before accepting a hit.
  Sample: BBEdit Lite 4.6 (MacAddict 041) loads its resource-fork PEF
  on `ppc` and quits cleanly. Regression tests in `tests/test_pef.py`.

- [x] **Two unnamed OS traps were called through null low-memory
  vectors.** BBEdit Lite 4.6 on a non-HFS volume calls trap `$A0BF`
  through `$6FC`, and MACAST Lite 2.1 calls `$A0C0` through `$700`;
  both jumped to address 0 (system error 10). Both slots now hold
  stubs like `$6F4`/`jCacheFlush` does, so each app takes its own
  error path. Samples: BBEdit Lite 4.6 (MacAddict 041, `iici`) and
  MACAST Lite 2.1 (MacAddict 047, `ppc`). Regression tests:
  `test_the_unnamed_bf_vector_is_code`, `test_the_unnamed_c0_vector_is_code`.

- [x] **Some InterfaceLib imports on the PPC side returned zero.**
  `GetWMgrPort`/`GetCWMgrPort` now return the GrafPtr rather than
  writing an out-pointer, `LMGetROM85`, `SetWinColor`, `HasDepth` and
  `GetCurrentProcess` delegate to the 68k glue, and
  `LMGetSFSaveDisk`/`LMSetSFSaveDisk` read and write the switched
  low-memory world; `DILoad`, `GetTime`, `ObscureCursor`, `DrawDialog`,
  `PtInRect` and `PBGetFCBInfoSync` were bound too. Samples from
  MacAddict 041-049; regression tests in `tests/test_ppc_imports.py`.

- [x] **A plug-in PEF inside a resource fork was loaded as the
  application.** A whole-fork PEF scan found a codec plug-in
  (`Dcmp`/`Ncmp`), so MACAST Lite 2.1 entered at the CPPC header
  `$AAFE0700` and the PPC core faulted fetching it. `_app_pef()` now
  accepts only a `cfrg`-named data offset, a plausible data-fork
  container or a `SHEL` resource; a fat app with no fragment of its
  own runs its 68k `CODE` even on the `ppc` model, which now has a
  68020 core for its emulator. Regression test:
  `test_app_pef_ignores_plugin_resources`.

- [x] **Lo3Bytes must always be `$00FFFFFF`.** Lowmem `$31A` held the
  addressing-mode mask (`$FFFFFFFF` on 32-bit models), so code that
  ANDs a resource reference entry's attributes-and-offset long with
  Lo3Bytes to get the 24-bit file offset kept the attributes byte in
  the offset. AppWare's `_ResourceStub` patch does exactly this, so
  every ADCR-compressed segment load read at a wild file position
  (`eofErr`, then segment loader error 15).
  Sample: Adventure Creator 2.0 (`Adventure_Creator_2.0.sit`, Garden
  mirror) — fails to launch before the fix, reaches its installer
  dialog after. Regression test:
  `test_lo3bytes_is_the_24_bit_mask_on_a_32_bit_machine`.

- [x] **`--dump-volume` loses installer-filled volumes.**
  `write_volume` serialised to a fixed 4MB image and raised
  `OutOfSpaceError` when an installer had filled the volume past
  that. It now doubles the image size until machfs can hold
  everything.
  Sample: Adventure Creator 2.0 installed onto an 8MB boot volume
  (4376K installed). Regression test:
  `test_dump_grows_past_the_default_image_size`.

- [x] **ScriptUtil verb −6 (`IntlTokenize`, selector `$8204fffa`) unimplemented.** macrt's `dispatch` fell through to its generic ScriptUtil unimplemented path, which returned an error code. Diary 4.1 calls this while building its registration validation object, gets the error, and silently aborts validation. Implemented real `IntlTokenize` in `macrt/m68k/glue_script.py` (TokenBlock → TokenRecs via the itl4 token table, synthetic US Roman fallback table, delimiter pairs and digraphs, tokenOverflow/stringOverflow result codes) plus dispatch entry `IntlTokenize`. Sample: Diary 4.1 (`Diary_4.1.sit`, Garden mirror) — registration validation proceeds past the token loop and the expected password is now emitted; gates (name > 3 chars, regnum ≥ 10 chars with `-` third char) intact.

- [x] **PPC apps whose PEF is bigger than their SIZE partition failed to
  load.** `display.py` allocated the PEF as one block in the app heap;
  when the block didn't fit (`no room in the heap for the PEF`) the
  process still started with no entry point and died at PC 4 with
  `PPC exception 0x60`. BBEdit 4.0 Demo asks for a 1000K partition but
  its PEF needs 1245K; HyperCard Player is similar (1050K vs 1074K).
  The PEF load now falls back to temporary memory's zone
  (`System.temp_heap()`, which grows toward the top of RAM) and the
  block is disposed when the process exits. Samples: BBEdit 4.0 Demo
  and HyperCard Player (MacAddict_004) — both load their PEF and run
  (HyperCard quits cleanly with no stack open).

- [x] **Some PPC apps keep their PEF in the resource fork.** The PEF
  load searched only the data fork for `Joy!peff`; apps whose PEF
  lives in a `'SHEL'` resource (Metrowerks-style shell, id 0) reported
  "no PEF container in data fork" and died at PC 4 with
  `PPC exception 0x60`. The load now falls back to searching the
  resource fork (container offsets are relative to the container
  start either way). Samples: System Sculptor Demo (MacAddict_007,
  `SHEL` 0, 120982 bytes) — loads and quits cleanly; same pattern in
  Bumbler DEMO, Fast Eddie 3.0a, Mac Appraiser 1.0.

- [x] **PPC apps branching to PC 4 after unimplemented imports that
  return 0.** Two shapes: (a) Blood Bath Demo PPC 1.35 called
  OpenResFile/SetEntries/MakeITable/ShowCursor/LMGet/SetCurDirStore —
  all unimplemented, returning 0 — then branched to address 4.
  Implemented all six (OpenResFile via the Resource Manager,
  SetEntries/MakeITable via the 68k colour glue, CurDirStore via
  lowmem); the app now reaches its missing-resources dialog.
  (b) Mah Jong Parlour Demonstration looks symbols up at runtime:
  GetSharedLibrary("PrivateInterfaceLib") + FindSymbol for
  GetEmulatorRegister/SetEmulatorRegister, both previously returning
  0 with nothing written through the out-pointer, then it called
  through the empty result and died at PC 4. GetSharedLibrary and
  FindSymbol are now implemented: FindSymbol synthesizes a stub +
  descriptor in the app heap, registers it in the stub map, and
  writes the descriptor address through the out-pointer. The app now
  quits cleanly through StdCLib exit. The PPC exception/fault paths
  also dump all registers under MACRT_PPC_TRACE.

- [x] **PEF relocation section first-offsets are byte offsets, not
  block counts.** `reloc_ops` treated the header's first-offset field
  as a count of 16-bit blocks; it is a byte offset from the start of
  the relocation area (the count field is the block count). SK8 1.2
  PPC has three relocation sections: with the block reading, the
  second section's program was taken from inside its loader strings
  (`unknown PEF relocation index opcode 0x706d`) and the PEF never
  loaded. It now loads (see the remaining SK8 entry problem below).

- [x] **CFM locates the fragment by the offset its `cfrg` resource
  names; a stray `Joy!peff` earlier in the data fork is not it.** RoF
  Shapes Patcher carries a stray PEF header 331 bytes before the real
  fragment (data-fork offset 332800 per its `cfrg`); scanning for the
  magic found the stray and failed parsing its loader strings. The
  PPC load now consults the `cfrg` `pwpc` entry's data-fork offset
  first (`cfrg_data_fork_offset` in `macrt/pef.py`) and only scans
  when the `cfrg` names no usable fragment. RoF Shapes Patcher now
  loads and quits cleanly.

- [x] **SK8 1.2 PPC entry descriptors point 2 bytes past their
  stubs.** Both the main and init descriptors in SK8 1.2 PPC's data
  section name code addresses ≡2 (mod 4) whose 4-aligned starts
  disassemble as clean Metrowerks descriptor stubs
  (`lwz r4,disp(r2); lwz r5,0(r4); mr r3,r2; mtctr r5; lwz r2,4(r4);
  bctr`); the TOC word is likewise odd. macrt jumps to the named
  address and dies at entry+4 with `PPC exception 0x60` before any
  import fires. Either SK8's PEF writer emitted descriptors 2 bytes
  late (and real CFM tolerated it somehow) or its section data sits
  2 bytes from where its container offsets say. Sample: SK8 1.2 PPC
  (MacAddict_016). Fixed in `PefLoader.load`: an entry address
  ≡2 (mod 4) snaps back 2 when the Metrowerks stub pattern
  (`_is_descriptor_stub`) sits at entry−2, and an odd TOC word aligns
  down when that lands on the TOC base or a section address — both
  pattern-guarded, so well-formed PEFs are untouched. Synthetic
  tests in `tests/test_pef.py`; the SK8 sample itself was not
  available to retest. macrt does not enter init descriptors at all,
  so the snap applies to the main entry.

- [x] **PPC `Alert`/`NoteAlert`/`GetOSEvent`/`PtrAndHand` were
  unimplemented (returned 0).** WormFood 1.3, Space Debris v1.4 (FAT)
  and NetPresenz all died on the missing `Alert` (dialog never shown,
  code carried on with garbage); Anarchie died at PC 4 after
  `PtrAndHand` left its template handle empty, so a pointer read from
  it was 0. All four now run (NetPresenz quits cleanly). The handlers
  delegate to the 68k glue (`Alert`, `NoteAlert`, `GetOSEvent`,
  `PtrAndHand`) like `StopAlert`/`ParamText` already did.

- [x] **PPC driver-install imports and an empty unit table.**
  `PtrToHand`, `GetDCtlEntry` and `DrvrInstall` were unimplemented,
  and the PPC-only Runner never built the 68k Machine whose init
  creates the Device Manager unit table, leaving `UTableBase` 0.
  MPEGSplit Fat PtrToHand-copies a 42-byte ".console" driver header,
  installs it at refNum −28 and fills in the entry; it faulted
  storing through the nil dereference. InterfaceLib's `DrvrInstall`
  takes `(headerHandle, refNum)` and its `GetDCtlEntry` returns the
  DCE handle (callers dereference), unlike Carbon's. The PPC Runner
  now creates the unit table when absent (same pattern as the
  `SysEvtMask` fix), and all three imports are implemented.
  MPEGSplit Fat runs to its console window.

- [x] **PPC TextEdit scrap and QD-state imports unimplemented.**
  `LMGetTEScrpHandle` returned 0 (a PPC boot never creates the scrap
  handle), faulting MPEGSplit Fat a second time past the driver
  install. Implemented `LMGetTEScrpHandle` (creates an empty scrap
  handle when absent), `LMSetTEScrpLength`, `TEPaste`, `TEUpdate`
  (within the region's bbox), and the delegations `TextFont`,
  `TextFace`, `TextSize`, `GetFontInfo`, `EmptyRgn`, `InvalRect`.

- [x] **PPC `FindFolder` stub wrote the folder-type OSType as the
  dirID.** The stub treated arguments 4/5 as out-pointers but stored
  argument 2 (e.g. `'pref'`) through the dirID pointer. Settlers II
  Demo then built an FSSpec against dirID `'pref'` and faulted. The
  handler now delegates to the 68k `FindFolder` glue; Settlers II
  Demo reaches its missing-data-files dialog.

- [x] **PPC PixMap imports unimplemented.** Shark! Shark! faulted
  copying the main screen's colour-table seed into its offscreen
  PixMap: `NewPixMap` returning 0 left the record pattern-filled.
  Implemented `NewPixMap`, `DisposePixMap`, `CopyPixMap`, `GetCTable`,
  plus `CopyBits`, `Microseconds` and `Random` delegations the game
  uses every frame. It now runs to its window.

- [x] **PPC `FSpCreate`/`FSpOpenDF`/`FSpGetFInfo`/`FSpSetFInfo`
  unimplemented.** GIFmation™ 2.1 (FAT) died at startup with "Could
  not initialize registration. This is a fatal error.": it
  FSSpec-creates its registration file in the Preferences folder,
  but the four imports returned 0 without creating or opening
  anything, so the following `FSWrite`s hit refNum 0 and failed.
  The handlers parse the PPC FSSpec layout (short vRefNum, long
  parID, Str63 name at +6 — the packed layout the 68k glue uses;
  the long/long layout garbled parID and failed every PBGetCatInfo
  BSNG's PPC host built from a spec) and call the Files layer
  directly; `FSpOpenRF` is included for symmetry.
  GIFmation now writes its registration file and runs in Demo Mode
  (3-frame animation limit), the correct unregistered behaviour.

- [x] **PPC `FindSymbol` cannot synthesize data symbols.** RealPlayer
  G2 looks up `__gSLMGlobal`, a global struct in its SLMGlobal
  fragment, and dispatches methods through nested fields. A
  synthesized callable descriptor read as that struct faults;
  returning `fnfErr` makes it branch through the unwritten symbol
  instead (PC 4). Sample: RealPlayer G2 (MacAddict_037, in the
  magazine-disks collection). The real fragment (in Mac OS 8.6's
  Shared Library Manager PPC) is a single 4-byte global starting
  null, filled by the Library Manager at runtime, so macrt
  synthesizes that runtime state instead of loading the fragment:
  in `_find_symbol` a `__`-prefixed name with no handler resolves to
  synthesized storage (`_dynamic_data_symbol_addr`) shaped for both
  of the guest's call patterns (a three-hop chain ending in a
  descriptor, and a field used as the descriptor directly), and the
  generic method stub (`_dynamic_method_result`) fills the init and
  query out-pointers and returns a fresh object on dispatch, whose
  fields lead back to the descriptor. Status calls keep the bare 0.
  Re-tested against the sample: RealPlayer passes the SLMGlobal
  lookup and dispatches, builds its File/Edit menus, and reaches its
  OS-version check, showing "This version of the Mac Operating
  System is not supported." on the `ppc` model with no faults and no
  unimplemented imports. Tests in `tests/test_ppc_imports.py`.

## Task list

Robustness improvements identified by comparing macrt with ROMAW
(https://github.com/wsidebottom/ROMAW) and systemless
(https://github.com/benletchford/systemless). All items are Python.

- [x] **Integrate the PlatterDex UI as an alternative to Finder
  (Filer) windows, enabled via `--tree`.** The entire PlatterDex file
  manager window replaces the classic Filer window: tree view, column
  view, and the sidebar items (Item information, Notes, Disk Usage
  docks). The window browses the same live volume/folder the Filer
  window would, and opening an item still launches it in the guest
  through the Display, not on the host.
  Done: `macrt/ui/tree_filer.py` (`TreeFilerWindow`, a Platterdex
  `MainWindow` over an in-memory catalog built from the live volume;
  opening delegates to a hidden FilerWindow), `DisplayConfig.tree` in
  `macrt/ui/display.py`, `--tree` in `macrt/demo.py`. Tests:
  `tests/test_tree_filer.py`.
- [x] **Deterministic clock for headless runs.** Fixed start time and
  tick-stepped clock (`--headless-start-time` style), instead of the
  wall clock, so survey runs reproduce exactly.
  Done: the guest clock in `macrt/toolbox/events.py`
  (`set_start_time`/`mac_seconds`/`parse_start_time`) fixes the epoch
  and restarts ticks at `STARTUP_TICKS`; `mac_time()`, file dates and
  Microseconds follow it. Plumbed as `System`/`DisplayConfig.start_time`,
  survey field `start_time` with `one`/`run --start-time`, and demo
  `--start-time`. Tests in `tests/test_survey.py` and `tests/test_cpu.py`.
- [x] **Strict play-script assertions.** Extend the survey step
  language with `run_until_pixel`, `assert_pixel`,
  `assert_memory_word` and `assert_audio_during`; required
  `version`/`clock` fields with unknown-field errors; automatic
  `failure.png` and the failed step's index in `report.json`;
  nonzero exit on failure; exact reference-image comparison with
  explicit tolerance and no automatic baseline regeneration.
  Done: the four steps in `macrt/survey.py` (`assert_pixel`/`run_until_pixel`
  `#RRGGBB[,TOL][,TIMEOUT]` with optional `not`, per-channel tolerance;
  `assert_memory_word` aligned 16-bit guest word; `assert_audio_during`
  secs,min non-silent samples via a counting speaker output). A strict run
  (assertions or `reference`) must say `version: 1` and
  `clock: "frontend_ticks"` (per run or in `defaults`; `one --version/
  --clock`); other values and unknown fields are list errors. `reference`/
  `reference_tolerance`: every named shot must match `reference/NAME.png`
  (end.png only if present), same size, per-channel tolerance, references
  never written. Failure stops the steps, leaves `failure.png`, sets
  `failed_step` (zero-based), `failure` and `assertions` in `result.json`,
  outcome `failed`, `one`/`run` exit 1. Tests in `tests/test_survey.py`.
- [x] **Content-addressed saves.** Saves under
  `saves/<full-SHA256-of-archive-bytes>/` with a `manifest.json`,
  `--save-dir` without launching, no-overwrite `--import-saves` with
  conflict checks, `--reset-preferences`, and persisting only
  user-changed files (fingerprint before import, final flush on
  shutdown).
  Done: `macrt/saves.py` (store under `$MACRT_DATA_HOME` /
  `$XDG_DATA_HOME/macrt` / `~/.local/share/macrt`; per-file
  `metadata.json` + `data.fork`/`resource.fork` under percent-encoded
  guest-path components; staging publish with rollback; `SaveStore`
  fingerprints volumes before restore and harvests only moved/new/
  deleted files at shutdown, host-folder volumes excluded as they
  write through). Wired through `DisplayConfig.save_root` (restore in
  `Display.__init__`, harvest in `flush_saves` at shutdown), demo
  `--save-dir`/`--import-saves`/`--reset-preferences`, and survey
  `saves` field / `one --saves` (`save_root` in `result.json`). Tests
  in `tests/test_saves.py`.
- [x] **Per-application preferences and Gestalt overrides.** ROMAW-style
  `[APPL.type.creator]` preferences: direct Gestalt overrides (e.g.
  `Gestalt('fs  ')={0,1}`), conditional rules, and system-version
  overrides with auto-bump after a "requires System X" alert and a
  restart preserving the launch operands.
  Done: `macrt/prefs.py` ([Defaults] then `[type.creator]`, hex
  components, `SystemVersion=x.y.z|0x....`, `Gestalt(sel)={err,val};`
  in order, `RuleNNNNNN=Version(lo):hi{...}` / `CRC('TYPE',id):0x..`,
  Executor CRC-16 ported). Applied at launch in `Display.launch`
  (before the thread starts), restored at exit; the Gestalt trap
  answers overrides after the application's own procs, before the
  table. Demo `--prefs` (default `macrt.prefs` in the data folder);
  survey `prefs` field / `one --prefs`. Auto-bump: a guest alert's
  text is searched (ROMAW's bounded parser and phrases, ported) before
  it shows; a required version newer than the one in force and ≤
  System 7.6.1 is written into the title's section and the launch
  restarts with the same operands (demo `execvp`, survey child
  relaunch). Tests in `tests/test_prefs.py`.
- [x] **Mount discipline.** Repeatable read-only locked `--mount`
  volumes (`-mount-ro`/`-mount-rw`), remembered mounts, and never
  launching executables from mounted volumes.
  Done: demo `--mount`/`--mount-ro`/`--mount-rw` (repeatable) mount disk
  images as volumes; `--mount-ro` sets `Volume.locked` (guest writes get
  `vLckdErr`); mounts are remembered in `macrt.prefs` [MountedImages]
  (`read_mounts`/`write_mounts` in `macrt/prefs.py`, persisted across
  launches, CLI overrides remembered); `macrt.macfile.open_disks`
  refuses any application that would be launched from a mounted volume
  (ROMAW discipline). Wired through `DisplayConfig.mounts` and
  `Display.__init__` (ro → `vol.locked=True`). Tests in
  `tests/test_mounts.py`.
- [x] **Trap-patch provenance.** Record who installed each trap patch
  (owner INIT/application, predecessor link, permanent vs.
  application-context), so `GetTrapAddress` answers and patch chains
  are auditable and leaks across applications are visible.
  Done: `TrapPatch(addr, owner, prev, permanent)` dataclass in
  `macrt/toolbox/system.py`; `System.init_patches` and per-process
  `Runner.patches` are now `dict[int, TrapPatch]`. `SetTrapAddress`
  records owner (`t.process.name`) and prev (the address replaced,
  None when restoring the stub); `trap_address`/`GetTrapAddress` return
  `patch.addr`; INIT patches copied into `init_patches` are marked
  permanent (controlpanel). All trap call sites (`segload`, `glue_events`,
  `glue_desk`, `glue_resources`, `runtime`) read `patch.addr`. `Guest`
  gained `patches`/`in_patch`/`in_gne_patch`. Survey `result.json` now
  reports each process's `trap_patches` (addr/owner/prev/permanent).
  Tests in `tests/test_trap_patches.py`; existing trap tests updated to
  the TrapPatch model.
- [x] **Explicit sidecar write style.** A `--sidecar-style` choice
  (AppleDouble `._` / `.AppleDouble` / `namedfork` `..namedfork/rsrc` /
  `.rsrc` / `%` Executor) for writing a plain file's resource fork back
  to a host folder, plus pre-launch size validation.
  Done: `HostStore` takes `sidecar_style` (default `None`: detected side
  else `._`, unchanged behavior) and `save()` writes the resource fork +
  Finder info to the chosen side file; `mount_folder` accepts and passes
  it. `DisplayConfig.sidecar_style` + demo `--sidecar-style` (validated
  against `_side_path` keys). The survey `._` loading path already works
  (`load_file`/`_side_fork` read AppleDouble `._name`), verified with a
  synthetic `._` sidecar holding a CODE resource; the segment-loader
  error-15 report needs the original Adventure Creator sample to confirm
  at the survey level. Tests added to `tests/test_sidecars.py`.
- [x] **Counters and profiling export.** Instruction-budget
  (68000 instruction cycles) and frame-phase (VBL/retrace/timers/
  deferred) profiling counters exported to the survey `result.json`
  per process (`cycles`, `frame_phase`).  Cycles are counted per block
  while the core is paced (`--speed`); unthrottled runs keep their
  timing (an always-on per-block hook slowed time-sensitive sound/VBL
  tests), so `cycles` is 0 unless the run was paced.  Done: `CPU.cycles`
  plus `Runner.cycles` / `Runner.frame_phase` in `macrt/m68k/runtime.py`,
  `macrt.m68k.cpu` block hook accumulates `cycles`, survey `result.json`
  gains `cycles` and `frame_phase` per process. No new tests yet; smoke
  verified with `survey one ... --speed 2`.
- [x] **Trap recording.** Record the traps a guest calls (word, program
  counter, kind) to a JSONL file, opt-in via `--record-traps` (demo) or
  `record_traps` / `one --record-traps` (survey), saved when the process
  exits.  Done: `macrt.trace` (`TrapEvent`, `TraceRecorder`, `TraceSink`
  with `load`/`compare` for replay parity), `Runner._record` hooked into
  `_trap`, `Display.launch(record=...)` creates the recorder and
  `_process_exited` saves it, survey `record_traps` field plumbed to
  `go()`.  Smoke verified: 33 traps recorded when Hello quit.
- [x] **TraceSink replay parity.** `TraceSink.compare(other)` reports
  every trap whose word, program counter or kind differs between two
  runs (or a run and a loaded recording), so regressions in trap
  handling are caught without re-running the guest.  Done: `macrt.trace`
  `TraceSink` (`load`, `compare`, `__eq__`, `__len__`); documented in
  `docs/running-apps.md` with a record/compare example; tested in
  `tests/test_trace.py`.
- [x] **Appearance Manager.** Apps that gate on `Gestalt('appr')`
  (`gestaltAppearanceAttr`) used to get "selector undefined" from
  macrt, so they took the pre-Appearance path or stopped. Done:
  `macrt/appearance.py` reports `gestaltAppearanceExists` for PPC
  models (Mac OS 8/9) and version 1.0.1 via `Gestalt('apvr')`;
  `glue_os.gestalt_table()` wires the selectors; all 30 `AppearanceLib`
  imports SmartScore 1.2 Demo needs are bound (Control Manager
  routines to 68k glue, theme/focus/accent routines answering sensibly,
  client registration as a no-op success); a `ThemeManager` registry
  reads `thme`/`THEM`/`pltn` theme assets (best-effort name/version
  parse) and `SetTheme`/`GetTheme`/`CopyThemeIdentifier`/`GetThemeBrush`
  /`SetAppearance` are bound as PPC imports; `discover_theme_assets()`
  auto-registers 'thme'/'THEM' resources from each app's resource fork
  at launch (`macrt/process.py`); theme rendering applies theme brush
  colors to push button, check box, radio button and scroll bar
  backgrounds (`macrt/toolbox/controls.py`); `ApplyThemeBackground`,
  `DrawThemeFocusRect`, `DrawThemeFocusRegion` and `DrawThemeEditTextFrame`
  are bound as real PPC imports that draw on the current port. Still to
  do: window frame/title bar theme rendering (WDEF) and appearance
  Apple events (`kAEAppearanceChanged`). Samples: `Gestalt 'appr'` is
  asked by BBEdit 4.0 and Lite 4.6 (MacAddict 004/041), BBEdit 6.x
  (MacAddict 053/075), GraphicConverter 4.x PPC, QuickTime 4.x,
  Outlook Express 5, Mailsmith 1.5.1, and many more; BBEdit 4.0
  (`1996.FQ3 Apple Technical Coordinator Toolkit`) previously failed with
  system error 12 (`_Unimplemented`) because PBDTGetPath (0xA060/$20) and
  PBDTGetAPPL (0xA260/$27) were unimplemented and trap word 0xA260 wasn't
  registered as FSDispatch. All three are now bound — PBDTGetPath returns
  the directory's HFS path, PBDT* selectors are no-ops returning noErr, and
  0xA260 shares the 0xA060 FSDispatch handler. BBEdit 4.0 runs
  successfully for short sessions; on longer runs (~10s+) it still calls
  _Unimplemented ($A89F) directly, a separate timing-dependent path worth
  further investigation.
- [x] **Networking translation layer: MacTCP, Open Transport, LocalTalk
  and DDP over host serial and Ethernet.** Done: `macrt/opentransport.py`
  implements Open Transport endpoint management over host sockets (a
  dummy Ethernet port backed by the host): endpoint open/close, bind,
  listen/accept, connect, send/receive, orderly/abortive disconnect,
  notifier UPP delivery via CallUniversalProc on the runner thread,
  async/sync/blocking modes, inet address resolution (gethostbyname),
  memory primitives (OTMemzero/Memset/Memcpy/StrCopy/AllocMem/FreeMem),
  and configuration DB. `Runner.ot` builds the driver lazily;
  `Runner._call_notifier` invokes guest notifier UPPs. All `OTClientLib`,
  `OTClientUtilLib`, `OTInetClientLib`, `OTUtilityLib`, `OTConfigLib`
  and `Apple;Carbon;Networking` symbols (6011 import sites across the
  survey) are bound — the 27 core routines have real socket-backed
  implementations, the rest return noErr/dummy values so networked
  titles launch and degrade gracefully instead of faulting.
  MacTCP (.IPP driver) already existed in `macrt/networking.py`.
  LocalTalk/DDP and a host serial-port backend remain as future work.
  Tests: tests/test_opentransport.py. Verified: iCab (MacAddict 053)
  runs with no OT unimplemented faults. Full suite 3272 passed.

- [x] **Bind the remaining high-frequency PPC shared libraries.** Library
  frequency across 80 surveyed images (MacAddict, Apple Site-Licensed,
  Info-Mac, BMUG, MacWorld, MacFormat), by import sites: `CarbonLib`
  (2055, partially bound), `InterfaceLib` (922, heavily bound), `MathLib`
  (299, bound), `StdCLib` (202, bound), `Apple;Carbon;Networking` (147,
  see networking task), `STRuntime` (138, bound), `ContextualMenu` (130,
  bound), `AppleScriptLib` (103, bound), the OT* families (~330 total,
  see networking task), `ObjectSupportLib` (65, bound), `SoundLib` (60,
  partial), `DragLib` (51, partial), `ICAp;InternetConfigLib` (51,
  bound), `Apple;Carbon;Multimedia` (48, bound), `AppearanceLib` (37,
  bound), `SpeechLib` (35, bound), `ThreadsLib` (32, no-op stubs),
  `NavigationLib` (25, bound), `WindowsLib` (12, bound), `Translation`
  (11, bound), `DisplayLib` (10, bound), `MenusLib` (10, bound),
  `ControlsLib` (9, bound), `URLAccessLib` (8, bound), `IconServicesLib`
  (6, bound). Most apps run today because unbound imports return 0
  (noErr) and apps take fallback paths; real implementations unlock more
  behaviour. Bound in frequency order; QuickTimeLib (165) **last**.

## Future features (recorded, not tasks)

- ROMAW JIT/AOT compilation, PowerPC/Mixed Mode/Carbon support,
  AFP/MacTCP networking and GPU rasterizers: native-code rewrites, not
  portable to macrt's Python/Unicorn 68K runtime. Recorded for
  completeness; deliberately not part of the task list above.
- **Qt6-backed QuickTime playback backend — implementable, not bundled.**
  `QuickTimeLib` and `Apple;Carbon;Multimedia` are currently no-op
  bindings (see the shared-library task above). A real backend mapping
  QuickTime movie playback to Qt6 `QtMultimedia` is feasible but would
  add an optional dependency; recorded here, deliberately not bundled.
  Mappings that work: `OpenMovieFile`/`NewMovieFromFile` → `QMediaPlayer`
  + `setSource`; `StartMovie`/`MoviesTask` → `play()`;
  `StopMovie`/`SetMovieRate` → `pause()`/`stop()`/`setPlaybackRate()`;
  `GetMovieDuration`/`GetMovieTimeScale` → `QMediaPlayer::duration()`
  (ms) + scale conversion; `GetMovieTime`/`SetMovieTimeValue` →
  `position()`/`setPosition()`; `GetMovieVolume`/`SetMovieVolume` →
  `QAudioOutput::volume()`; `GetMoviePict` →
  `QVideoSink::videoFrame().toImage()` → `QPixmap`;
  `GetMediaHandlerDescription` → `QMediaFormat`. No Qt6 counterpart
  exists for movie editing (`AddMediaSample`, `InsertMediaIntoTrack`,
  `BeginMediaEdits`/`EndMediaEdits`, `CreateMovieFile`,
  `AddMovieResource`, `UpdateMovieResource`), movie controllers
  (`NewMovieController`, `MCDoAction`, `MCSetMovie` — needs a custom
  QWidget overlay), image-sequence compression (`CompressImage`/
  `DecompressImage`, `CDSequence*`, `DecompressSequenceFrameWhen`,
  `GetMaxCompressionSize`), QTVR, or the music sequencer (`SC*`,
  `NAPlayNote`; Qt has no MIDI module). `snd` resources need parsing
  before `QAudioSink` can play raw PCM. Requirements for a backend:
  (1) handle registry mapping movie/controller/media refs to Qt
  objects; (2) a `QIODevice` bridge over guest HFS file bytes so Qt
  can read emulated-disk movies; (3) offscreen `QVideoSink` feeding
  the guest QuickDraw port; (4) QuickTime time-scale ↔ Qt
  milliseconds conversion; (5) optional `PyQt6`/`PySide6`
  `QtMultimedia` dependency — neither is installed here today.

## Open

- [x] **MindVision Installer V5 dialogs don't respond to survey clicks.**
  Sample: Rollover Generator 2.0 (`rollover-generator-20.bin`, its
  `Install Rollover Generator` app) and OneClick v1.4 (`OneClick_v1.4.sit`,
  its `OneClick v1.4 Installer` app). The installer draws its "Click the
  Install button to install" / "Continue..." dialog and calls
  `ModalDialog` (e.g. OneClick at `$097318`). Survey `c H,V` clicks (and
  `K Return`) produce no visible change and no install: 68k `mouseDown`
  events reach the guest's event queue but the ModalDialog filter proc
  (non-null `filter_proc`) doesn't select the button. Compare with
  `_modal`'s `else: _standard_filter(...)` path in
  `macrt/m68k/glue_dialogs.py` — a guest-supplied filter proc is called
  via `t.call(filter_proc, ...)` and may need its event/args checked.
  Diary 4.1's Register dialog (a different, non-MindVision dialog) does
  respond to clicks and typing, so survey input itself works.
  Fixed: the fault was in `_select`, not the filter proc. VISE dialogs
  put a disabled backdrop userItem (item 3, type 0, disabled) overlapping
  the enabled Continue/Install button, and `_select` took the first
  containing item, so the button was shadowed. `_select` now skips
  disabled non-controls and unhittable controls when finding the item
  under the point (disabled controls still go through TrackControl as
  before). Validated end-to-end under macrt: OneClick click-through
  (splash→EULA→Read Me→destination→alert→Installing→"Installation was
  successful") and Rollover Install click installs. Dialog tests pass.

- [x] **PEF container header parse was wrong.** `macrt/pef.py` invented an
  ELF-like header after the `Joy!peff` magic and read sectionCount /
  instSectionCount from the date/version fields, producing bogus counts
  (e.g. 46779 sections) and a section-table offset of 0. The real Inside
  Macintosh container header is 40 bytes (`Joy!` `peff` `pwpc`
  formatVersion dateTimeStamp oldDefVersion oldImpVersion currentVersion
  sectionCount instSectionCount reservedA) with the 28-byte section headers
    starting at offset 40. Rewrote `_parse` accordingly and made
  `data_fork_is_pef`/`pef_container_offset` locate `Joy!peff` anywhere in
  the data fork (JewelCaseIllustrator's PEF starts at data offset 1024,
  Word Merge's at 219648). `display.py` now loads every PEF section at a
  distinct contiguous address from `0x10000` instead of letting them all
  overlap at default address 0, and enters via the first code section when
  the loader's `main_section` names a data section. Sample: FinderMind
  Controller, Sheepshead 1.1.3, JewelCaseIllustrator 1.9.5,
  Word Merge Pro 1.0.1 Demo (Garden mirror `.sit` files).

- [x] **PowerPC applications run to a usable state.** PEF container header
  parse corrected; `unpack_pattern` (kinds 0-4), `relocate_section`, and
  `PefLoader.load()` returning `LoadedPef` (commit `d1869a6`); CFM loader
  header/pattern unpack/relocation program. PEF loads into one heap block
  of the app's partition; import space with per-import stub + descriptor;
  stub `sc` interception in `_run_ppc`; `dispatch_import` re-raises
  `ProcessKilled`; `BuildImportSpace`; `HANDLERS` 427 entries (commit
  `macrt/ppc/imports.py`). PPC model `mmu_32_bit=True`; world switch in
  `_run_ppc`; PPC handlers use `t.process.world.r32/w32`; `SetApplLimit`
  clamps to stack; `MaxApplZone` = `heap.grow(limit)`.
  Endpoints validated under survey `one` (Garden mirror `.sit` files):
  - JewelCaseIllustrator 1.9.5: runs; SuperCard dialog DLOG/DITL 600
    renders, "Never heard of that handler." modal is dismissible
    (`on mouseUp` script semantics live in SuperCard, not macrt).
  - Sheepshead 1.1.3: quits after splash (`DrawString` → `ExitToShell`);
    no unimplemented imports remain. The PPC 1.1.3 sample is not in
    the magazine-disks collection; its 68K `Sheepsheaddemo 1.03`
    (MacWorld 99-02 CD1) was re-run on current HEAD and reaches the
    card table (`Your Cards & Card Table`, running, no unimplemented
    traps) on the `iici` model.
  - Word Merge Pro 1.0.1 Demo: quits cleanly after `CustomGetFile`
    unimplemented (Standard File/component semantics would be needed to
    proceed past it). Re-run on current HEAD from MacAddict 040
    (Dec 1999): still a clean quit, now with no unimplemented imports
    recorded.
  - FinderMind Controller: quits cleanly via STRuntime stand-ins
    (minimal framework fragments; no real window). Not present in any
    magazine series catalog checked (MacAddict, MacWorld, MacUser,
    MacLife, The Mac, MacFormat, CD-ROM Today `dtc.txt` indexes), nor
    is JewelCaseIllustrator 1.9.5; those two endpoints stand on the
    original Garden-mirror validation above.
  - BSNG 2.6 CPPC plugins (Adobe SNC 1.2 PPC, GifDANCER 1.x): the host
    passes `*CPPC_handle` (32-byte `$AAFE0700` header + PEF at +32) as
    the UPP to `CallUniversalProc`; `_load_cppc_fragment` loads and
    relocates the plugin PEF with its own import space (stubs carry the
    plugin TOC), cached per buffer. Init/ItemHit/Cleanup/CalcHit all
    execute; GifDANCER CalcHit on an empty Personal Code correctly
    returns -100001 with its alert. End-to-end verified: typing
    prefix/version/seed and invoking CalcHit (Return or mouse) yields
    a serial (e.g. `ANW801R77000000-100-117` for seed 12345).
    `TEUpdate`'s PPC handler had its arguments swapped (rect treated
    as handle), so TE fields never drew text; fixed. Re-verified on
    current HEAD: the panel renders with all three plugins listed and
    Return-key CalcHit produces a serial (`ANW801R7000000-100-117` at
    the default seed, no unimplemented imports); the other four
    survey volumes above are no longer on disk to re-run. DiskTracker
    2.x.x (siddhartha) also executes end to end this way (Init fills
    Name/Code, Calculate on an edited name regenerates the code,
    Random generates a pair), but only under survey `--model ppc`:
    under a 68K model the fat host runs its 68K code, whose plugin
    calls never reach the PPC `CallUniversalProc` import, so CPPC
    plugins silently do nothing (blank panel, no error) — as on a
    real 68K-only machine, which cannot load a PPC fragment at all.
    Survey
    coordinate clicks on this hand-built PPob window land ~22px above
    the drawn field (guest PPob title inset vs macrt frame), so
    probing uses y-22 clicks; guest-side behaviour is unaffected.
  Stack: `StackSpace` = bytes below SP down to ApplLimit; stack is the
  partition stack area (ApplLimit..CurStackBase), not room in the PEF
  block (`+16` only). `TickCount` for PPC-only runs uses the host tick
  clock; `SysEvtMask` defaults `0xFFEF`. `GetIndResource`/`Get1IndResource`
  return the handle in r3 (not arg3). `GetVol` PPC order = name (r3),
  vref short (r4); `FSOpen` uses `fsRdWrPerm=3`. Debug prints in
  `macrt/ppc/imports.py` and `macrt/process.py` are gated behind
  `MACRT_PPC_TRACE`.

- [x] **Survey `one` does not pick up an AppleDouble `._` sidecar.**
  Given the data-fork file plus its `._` resource-fork sidecar, the
  app fails with segment loader error 15 (`CODE 1 isn't in the
  application`); the same app as a hand-built MacBinary launches.
  Sample: Adventure Creator 2.0 extracted as
  `Adventure Creator 2.0` + `._Adventure Creator 2.0`
  (from `Adventure_Creator_2.0.sit`). Root cause: some writers
  (unar's) put a data-fork entry in the AppleDouble header whose
  span runs past the sidecar's end — that entry describes the file
  beside it, not bytes in the sidecar, but `_parse_apple_single`
  rejected the whole sidecar as cut short, leaving an empty
  resource fork. All three AppleDouble readers
  (`_parse_apple_single`, `_side_fork`, `_peek_apple`) now skip an
  out-of-range AS_DATA entry in an AppleDouble header instead.
  Regression test in `tests/test_files.py`
  (`test_apple_double_with_a_data_entry_past_its_end_keeps_its_resource_fork`);
  the Adventure Creator sample was not available to retest.

- [x] **BSNG host mouse clicks on Random/Calculate do not dispatch**
  under survey. Keyboard activation (`K Return` for Calculate)
  works; the Random button has no proven GUI trigger, so plugin
  random generation is only exercised host-side.
  Sample: BSNG 2.6 with a `SNpl`/`BSNG` plugin loaded (e.g. the
  PowerLisp plugin, code `PARIS`). Root cause in survey's `@`
  dialog-item click: the item rect is dialog-local, but it was
  clicked as if Mac-global, landing the click the dialog's origin
  away from the button (Return worked because it is the default
  button, needing no position). `_click_dialog_item` now converts
  the rect center with the dialog record's `local_to_global` and
  passes Mac-global coordinates to `press` (which converts to host
  coordinates itself — the old code converted twice), and skips
  hidden items. Regression test in `tests/test_survey.py`
  (`test_clicking_a_dialog_item_clicks_its_global_place`); the BSNG
  sample was not available to retest.

- [x] **On-disk catalog IDs are not preserved when a volume loads.**
  `Volume.add` assigns fresh sequential cnids from `FIRST_CNID` (16)
  to any node with `cnid == 0`, and the machfs `OnDisk` objects macrt
  adopts carry no cnid, so every file's real catalog ID is lost.
  Software that compares its own cnid against a baked-in value then
  misbehaves. Sample: HAND-Off II 2.2.5 installer
  (`Hand-Off_II_2.2.5.sit`, Garden mirror): CODE 1 +0x3b2 calls
  PBGetFCBInfo on `CurApRefNum` and compares the cnid at
  parameter-block offset +32 against `$2231` (the installer file's
  cnid in the master diskette's catalog, verified in the raw
  catalog record); under macrt the installer always reports "This
  installer must run from the original diskette." even when run
  from the original image seeded into a boot volume. Preserving
  on-disk cnids (machfs would need to surface them) would make the
  check pass unmodified. Fixed: `_read_hfs` and `read_hfsplus` now
  store the catalog ID on the machfs node (`node.cnid`),
  `ImageStore.mount` propagates it, and `Volume.add` keeps a
  preserved ID (advancing `next_cnid` past it so fresh IDs never
  collide; a taken ID — a hard link seen twice — still gets a fresh
  one). Tests in `tests/test_file_system.py`, including an HFS+
  file carrying the baked-in `$2231`.

- [x] **`--dump-volume` after a `--boot-image` run dumps the boot
  mount, not the mount the app ran on.** Survey with `--app` +
  `--boot-image` runs the app against one mount of the image, but
  `write_volume(d.system.files.boot, ...)` serialises the separate
  boot mount's tree. Verified by node identity: the Resource
  Manager's `_update` wrote the patched fork (265097 B) to File node
  A during the run, while dump walked node B (pristine, 264761 B)
  and the dumped image still showed the unpatched bytes. In-guest
  close+reopen read-back confirmed the patch persisted in the app's
  mount. Sample: CourseBuilderPatcher patching Course Builder Demo
  on a seeded boot volume (psng survey run). Dump should target the
  volume the launched app actually ran from. Fixed by mounting the
  image once: `load_volume` tags each volume with its resolved host
  path (`source_path`, also set by `_volume_or_file` when it was
  handed bytes), and `mount_folder` dedupes by that path — the boot
  image named again as a disk returns the boot volume itself, so
  the app's writes and `--dump-volume` walk one tree. Test in
  `tests/test_file_system.py`
  (`test_the_boot_image_named_as_a_disk_is_one_volume_not_two`).
