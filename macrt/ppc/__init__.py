"""
The PowerPC side of macrt: the CPU core and trap dispatcher, which together
run PowerPC applications (System 7.1.2 through Mac OS 9).

    cpu       the processor: unicorn's ppc core on the guest RAM
    traps     trap dispatch: system calls through SC, routine descriptors

Unlike the 68k side, PowerPC Macs don't use A-line traps.  A PowerPC
application makes a system call with the sc instruction, which vectors
to the exception table at offset 0xC00.  Mixed Mode routine descriptors
carry an ISA field (68k or PowerPC) that tells the caller which engine
to run.
"""
