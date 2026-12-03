

# How does hazelnut-gb-emu work?

Hazelnut is a GameBoy, GameBoy Color emulator written in python. Python is quite slow, so how does it survive
the double speed mode (8 MhZ) of the GameBoy Color, even with sound? The answer is trading accuracy for speed,
and the PyPy JIT :)




### The CPU
The CPU is an SM83 processor that is emulated one instruction at a time. It is quite accurate in terms of instruction execution, 
it passes ```cpu_instrs.gb``` from the blargg's test suite.
The instructions are actually parsed from a `.json` file for the first time: 
the opcodes, the amount of time they take (in clock cycles) are all obtained from `Opcodes.json`.
Normally on real hardware, every
unit is ticked with the master clock of the GameBoy (4 MHz). A standart way of an emulator doing this is to tick every unit sequentially, the way with the most atomicity: one master clock cycle.
But because the CPU is instruction stepped in Hazelnut, an instruction is exclusively being executed over the clock cycles of that instruction. 
Hazelnut therefore executes one instruction and feeds the instruction's elapsed cycles into the CPU timers and the APU. 

One issue was that I assumed each conditional branching instruction like `JP` or `CALL` indefinitely took the same amount of cycles each time, which is wrong. This assumption for example caused Robocop 2 to stall on the GameBoy, due to a strict scanline number check to begin a pregame loop.

Another challenge I faced while developing the CPU was the initial mistake of
making an instruction handler extremely general: like `LD`. I learned
the hard way that generality comes with a cost: performance. the `exe_INS_LD` function,
instead of dispatching separate controllers for each opcode of the `LD` instruction tree,
tries to handle it all in one call. 


Enough about the CPU... what about the PPU?

### The PPU
The PPU on real hardware naturally gets ticked with one master clock cycle as well.
What Hazelnut does instead reveals the whole architecture of the emulator. 
The `GbPPU` class is actually incapable of advancing by one master clock tick.
It instead executes one scanline mode (OAM scan, Drawing, HBLANK) and then advances every _other_ unit:
```
def scanline_PPU_modes(self):
    # timer tick are inside cpu burst calls
    self.PPU.OAM_scan(self.PPU.get_context())
    self.CPU_APU_burst(80 - self.cpu_debt)
    # recall because CPU burst may change the context
    self.PPU.drawing_mode(self.PPU.get_context())
    self.CPU_APU_burst(172 - self.cpu_debt)
    self.PPU.HBLANK_mode()
    self.CPU_APU_burst(204 - self.cpu_debt)
```

For GameBoy Color:

```
def scanline_PPU_modes(self):
    if self.DMG_compat:
        return super().scanline_PPU_modes()
    # double ticks fed into the CPU if double mode
    self.PPU.OAM_scan(self.PPU.get_context())
    self.CPU_APU_burst((80 << self.speed_mode) - self.cpu_debt)
    ...
    ...
    ...
     if self.HBLANK_DMA:
        self.handle_HBLANK_DMA()
        # the cpu sleeps 34 or 68 clock cycles if hblank DMA happens
        DMA_time = 32 << self.speed_mode
        self.tick_timers(DMA_time)
        hblank_cpu_APU_burst = (204 - DMA_time) << self.speed_mode
    else:
        ...

```

There is also possible direct memory access during the HBLANK in GameBoy Color.
This is fit into the scanline boundary architecture by inserting another conditional 
function call as you can see above.

This architecture may seem rough, but it is successful for emulating almost all games on the GameBoy and GameBoy color!
How? For the following inferred reasons (from the most obvious one to the least):

- Most commercial games do not depend on cycle accuraccy.
- The CPU already can't read from `VRAM` (which the PPU draws from) during the majority of the scanline.
- Most games sync their routines and loops on the beginning of each scanline, this is encouraged by the GameBoy
via available hardware interrupts.
- Even if phase, sync problems occur; because most games ultimately sync at scanline boundaries, 
the state converges to an accurate one.


You might have realized the `self.cpu_debt`. This is a natural consequence of instruction stepping.
For example the OAM scan mode always takes 80 clock cycles. 
However the last executed during the burst after the OAM scan step can be of arbitrary cycles:
``` 
cycles_passed = 0
while cycles_passed < clock_cycles:
    ins_cycles = self.SM83_processor.tick_one_ins()

    self.tick_timers(ins_cycles)
    self.handle_serial(ins_cycles)
    cycles_passed += ins_cycles

    ...
    ...
    ...

# get debt
self.cpu_debt = cycles_passed - clock_cycles
```

For graphics I use `pygame`! 

For the GameBoy, the drawing is done on an 8 bit surface:

```
self.pgdisplay = pygame.image.frombuffer(self.buffer, GB_LCD_RES, "P")
for i in range(4):
    self.pgdisplay.set_palette_at(i, GB_LCD_PALETTE_rgb[i])
```

The DMG palette is customizable! How? The GameBoy's "pixels" in VRAM are actually
2 bit palette indices that refer to a palette; which are contain indices themselves that point to
actual colors. For example:

a palette can be, chosen by the program:

```
palette := [01, 11, 10, 00]
```

A pixel at VRAM might be:

`01`

Then the final colour is:

```
COLORS[palette[01]] == COLORS[11]
```

the `COLORS` array is programmable!


The GameBoy Color instead uses an 16 bit surface to handle rgb555:

```
self.rgb555_masks = (0x001F, 0x03E0, 0x7C00, 0x0000)
self.pgdisplay = pygame.Surface(GB_LCD_RES, depth=15, masks=self.rgb555_masks)
self.proxy = self.pgdisplay.get_view("0")
self.buffer = bytearray(GB_LCD_RES[0] * GB_LCD_RES[1] * 2)
```

Because `SDL` uses double buffering, the master surface must be updated after updating 
the GameBoy surfaces. This is done at 60 FPS, not after each scanline end (HBLANK).


### The APU

The APU resamples the channels of the GameBoy and mixes them at a rate of 44100 kHz.

Each channel amplitude is averaged over 96/95 clock cycles to achieve resampling.

It also uses lazy sync:
It updates only when there is a write to the sound registers:
```
def handle_sound_write(self, a, v):
    self.gameboy.flush_APU()
    ...
    ...
    ...
```
or after a certain amount of clock cycles (2<sup>12</sup> currently):
```
if self.APU.audio_on():
    old = self.pending_APU_cycles
    self.pending_APU_cycles += ins_cycles >> self.speed_mode
    if old // 4096 != self.pending_APU_cycles // 4096:
        self.flush_APU()
    ...
    ...
    ...
```
This is indeed possible via methods that can handle ticking the APU state with multiple cycles.
For example, the frame sequencer ticks at a certain rate to sweep frequency and envelope, hazelnut calculates
the minimuum remaining cycles for the sequencer edges and ticks each channel over that value.
And of course, the waveforms of each channel must be able to advance over multiple clock cycles.

The APU still has issues with popping though, which is caused by buffer underruns that I am currently trying to fix.


### The PyPy Runtime

The contribution of the PyPy runtime is straightforward: it compiles code, at runtime, that execute millions time per second.
Which speeds up Hazelnut drastically.
Its effect is undeniable, however without the current architecture, PyPy's JIT is not sufficient for cycle accuracy (without Cython bindings),
especially with the double speed mode.


### State Snapshotting
This feature is quite new so have some mercy :D
Currently, snapshotting is done via pickling the whole `Gameboy` object, then reloading it via `.dumps`.
Because `pygame` surfaces aren't picklable (is that a word?) It omits the `pgdisplay` attribute upon pickling the `GbAPU` object
and the `sock` attribute (Which I plan to use for future serial play). I might switch to a custom way of snapshotting
because serialization via `pickle` seems costly.


### What about the AI usage?

This is a tricky issue. Sometimes when I try to share my project and be transparent about my AI usage,
people mistake the repo for being vibecoded or being slop. I used AI only and only for assisting me on debugging faulty behavious 
of tests, commercial games, and rarely optimizing the PPU. That is all. I spent months of creating the emulation core testing games and I handwrote _everything_.
I am saying all this because there is a such a repulsive reaction to creation with AI these days (often justifiably). My usage on AI doesn't bother me, I could have written
dedicated debugging tools; I understand what I built and I am satisfied with what I learnt. I just wanted it to be more efficient and honestly easier. Sometimes it bothers me that I could
have written my own disassembler, which I plan on doing soon. That's it.



