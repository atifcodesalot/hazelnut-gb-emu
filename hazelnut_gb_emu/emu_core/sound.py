from .memory import GBMemoryController
import pygame
from .auxiliary import BO

PCM_SAMPLE_RATE = 44100
MASTER_CLK = 0x400000


# frame sequencer periods
FRAME_SEQ = 0x10000
COUNTER_SEQ = FRAME_SEQ >> 2
SWEEP_SEQ = FRAME_SEQ >> 1
# envelope sequencer period
ENV_SEQ = FRAME_SEQ


BUFFER_UPDATE_TIME = 0.2  # in seconds
BUFFER_SIZE = int(PCM_SAMPLE_RATE * BUFFER_UPDATE_TIME)

def init_mixer():
    # mono sound for now
    pygame.mixer.init(
        frequency=PCM_SAMPLE_RATE,
        size=8,
        channels=1,
        # dont allow any changes to the mixer (looking at you windows)
        allowedchanges=0,
    )
    #

init_mixer()

SILENCE = 0x80

# APU implementation, still has stuff unimplemented


class GBPulseWave:
    duty_pattern = [
        [0, 0, 0, 0, 0, 0, 0, 1],
        [1, 0, 0, 0, 0, 0, 0, 1],
        [1, 0, 0, 0, 0, 1, 1, 1],
        [0, 1, 1, 1, 1, 1, 1, 0],
    ]

    def __init__(self, duty_cycle, period):
        self.duty_cycle = duty_cycle
        # in dots
        self.period = period
        # amplitude repetition
        self.amprep = self.period >> 3
        self.set_waveform()
        self.phase = 0

    def sample_for(self, cycles):
        ons = 0
        wave_remaining = self.period - self.phase
        if wave_remaining > cycles:
            rem = wave_remaining - cycles
            ons += ((self.waveform >> rem) & ((1 << cycles) - 1)).bit_count()
            self.phase += cycles
            return ons
        ons += (self.waveform & ((1 << wave_remaining) - 1)).bit_count()
        cycles_remaining = cycles - wave_remaining

        periods, period_rem = divmod(cycles_remaining, self.period)
        ons += periods * self.duty_time * self.period
        ons += (
            (self.waveform >> (self.period - period_rem)) & ((1 << period_rem) - 1)
        ).bit_count()
        self.phase = period_rem
        return ons

    def set_duty_time(self):
        self.duty_time = self.duty_cycle * 0.25 if self.duty_cycle else 0.125

    def set_waveform(self):
        repeats = [0, (1 << self.amprep) - 1]
        self.waveform = 0
        for bit in self.duty_pattern[self.duty_cycle]:
            self.waveform <<= self.amprep
            self.waveform |= repeats[bit]
        self.set_duty_time()

    def set_period(self, new_period):
        self.period = new_period
        self.amprep = self.period >> 3
        self.phase %= self.period
        self.set_waveform()

    def set_duty(self, new_duty_cycle):
        self.duty_cycle = new_duty_cycle
        self.set_waveform()


class GBPulseChannel:
    def __init__(self, memctl: GBMemoryController, num):
        self.memctl = memctl
        self.num = num
        self.pw = GBPulseWave(
            *[
                0,
            ]
            * 2
        )
        self.get_registers()
        self.get_period()
        self.get_volume()
        self.get_duty_cycle()
        self.get_len_counter()
        self.env_timer = 0  # envelope timer
        self.sample_accumulator = 0

        self.active = False

    def get_period(self):
        self.period_value = (
            (self.reg_hi_ctl.value & 0x07) << 8
        ) | self.reg_period_lo.value
        self.pw.set_period((2048 - self.period_value) << 5)

    def get_volume(self):
        self.volume = (self.reg_vol_env.value >> 4) & 0xF

    def set_volume(self, new_volume):
        self.volume = min(max(0, new_volume), 0xF)

    def get_duty_cycle(self):
        duty = (self.reg_duty_timer.value >> 6) & 0x3
        self.pw.set_duty(duty)

    def get_registers(self):
        offset = 5 * self.num
        self.reg_duty_timer = self.memctl.io_registers[0xFF11 + offset]
        self.reg_vol_env = self.memctl.io_registers[0xFF12 + offset]
        self.reg_period_lo = self.memctl.io_registers[0xFF13 + offset]
        self.reg_hi_ctl = self.memctl.io_registers[0xFF14 + offset]

    def accumulate_for(self, cycles):
        self.sample_accumulator += self.pw.sample_for(cycles) * self.volume

    # accumulation step for an inactive channel with DAC on
    # until the High Pass filter is implemented in the future
    def accumulate_silence(self, cycles):
        self.sample_accumulator += 7.5 * cycles

    def get_trigger(self):
        if self.reg_hi_ctl.value >> 7 & 1:
            self.trigger()

    def get_DAC(self):
        if not self.DAC_on():
            self.turn_off()

    def get_len_counter(self):
        self.ltimer = 0x40 - (self.reg_duty_timer.value & 0x3F)

    def update(self, regnum):
        if regnum == 1:
            self.get_duty_cycle()
            self.get_len_counter()
        elif regnum == 2:
            self.get_DAC()
        elif regnum == 3:
            self.get_period()
        elif regnum == 4:
            self.get_period()
            self.get_trigger()

    def trigger(self):
        if not self.DAC_on():
            return
        self.active = True
        self.get_volume()

        master = self.memctl.io_registers[0xFF26].value
        self.memctl.io_registers[0xFF26].value = BO.set_nth_bit(master, self.num)

        # reset the length timer
        if self.ltimer == 0:
            self.ltimer = 0x40
        self.env_timer = (self.reg_vol_env.value & 7) or 8
        self.pw.dots = 0

    def DAC_on(self):
        return self.reg_vol_env.value & 0xF8 != 0

    # does not turn the DAC off
    def turn_off(self):
        master = self.memctl.io_registers[0xFF26].value
        new_master = BO.res_nth_bit(master, self.num)
        self.memctl.io_registers[0xFF26].value = new_master
        self.active = False


class GBChannel1(GBPulseChannel):
    def __init__(self, memctl):
        super().__init__(memctl, num=0)
        # sweep register only for channel 1
        self.reg_sweep = self.memctl.io_registers[0xFF10]
        self.sweep_timer = 0
        #
        # shadow register
        self.shadow = 0

    def get_sweep_timer(self):
        self.sweep_timer = self.reg_sweep.value >> 4 & 7

    def update(self, regnum):
        super().update(regnum)
        if regnum == 0:
            self.get_sweep_timer()

    def trigger(self):
        super().trigger()
        # reset the sweep timer
        self.get_sweep_timer()
        self.shadow = self.period_value
        sweep_ctl = self.reg_sweep.value
        step = sweep_ctl & 0x7
        if step != 0:
            dfreq = self.shadow >> step
            sweep_dir = sweep_ctl >> 3 & 1
            if not sweep_dir:
                if self.shadow + dfreq > 0x7FF:
                    # if the sweep would overflow
                    # upon triggering turn off immediately
                    self.turn_off()


class GBChannel2(GBPulseChannel):
    def __init__(self, memctl):
        super().__init__(memctl, num=1)


# voluntary waveform channel
class GBChannel3:
    def __init__(self, memctl):
        self.memctl = memctl
        self.get_registers()

        self.dots = 0
        self.phase = 0
        self.phase_rem = 0
        self.sample_accumulator = 0

        self.get_period_step()
        self.get_volume()
        self.get_len_counter()
        self.active = False

        # 32 4 bit samples
        self.cached_wave = [0] * 32

    def cache_waveform(self):
        m = self.memctl
        for i in range(16):
            b = m.io_registers[0xFF30 + i].value
            self.cached_wave[2 * i] = (b >> 4 & 0xF) >> self.volshift
            self.cached_wave[2 * i + 1] = (b & 0xF) >> self.volshift

    def accumulate_for(self, cycles):
        self.dots += cycles

        # get the wrapped period
        periods, cycle_shift = divmod(cycles, self.period)

        norm_cycles = max(cycle_shift - self.phase_rem, 0)
        phase_shift, phase_mod = divmod(norm_cycles, self.amprep)

        cw = self.cached_wave
        if periods:
            wave_sum = sum(cw) * self.amprep
            self.sample_accumulator += wave_sum * periods

        # Complete waveforms only: phase state is unchanged
        if cycle_shift == 0:
            return

        # Still inside the current amplitude
        if 0 < self.phase_rem and cycle_shift < self.phase_rem:
            self.sample_accumulator += cw[self.phase] * cycle_shift
            self.phase_rem -= cycle_shift
            return

        if self.phase_rem > 0:
            # if the phase remainder is non zero
            self.sample_accumulator += cw[self.phase] * min(self.phase_rem, cycle_shift)
            if cycle_shift >= self.phase_rem:
                self.phase += 1

        # after normalizing to phase start
        shifted_phase = self.phase + phase_shift
        if shifted_phase > 31:
            self.sample_accumulator += sum(cw[self.phase :]) * self.amprep
            remaining = shifted_phase - 32
            self.sample_accumulator += sum(cw[:remaining]) * self.amprep
        else:
            self.sample_accumulator += sum(cw[self.phase : shifted_phase]) * self.amprep

        self.phase = shifted_phase % 32
        self.sample_accumulator += cw[self.phase] * phase_mod
        self.phase_rem = self.amprep - phase_mod if phase_mod != 0 else 0

    def accumulate_silence(self, cycles):
        self.sample_accumulator += 7.5 * cycles

    def get_registers(self):
        self.reg_DAC_en = self.memctl.io_registers[0xFF1A]
        self.reg_timer = self.memctl.io_registers[0xFF1B]
        self.reg_volume = self.memctl.io_registers[0xFF1C]
        self.reg_period_lo = self.memctl.io_registers[0xFF1D]
        self.reg_hi_ctl = self.memctl.io_registers[0xFF1E]

    def get_period_step(self):
        P = ((self.reg_hi_ctl.value & 0x07) << 8) | self.reg_period_lo.value
        self.amprep = (2048 - P) << 1
        self.period = (2048 - P) << 6

    def get_volume(self):
        self.volume = (self.reg_volume.value >> 5) & 0x3
        self.volshift = max(self.volume - 1, 0)

        # update cached wave
        if self.volume == 0:
            self.cached_wave = [0] * 32
            return

        for i in range(32):
            self.cached_wave[i] >>= self.volshift

    def get_trigger(self):
        if self.reg_hi_ctl.value >> 7 & 1:
            self.trigger()

    def get_DAC(self):
        if not self.DAC_on():
            self.turn_off()

    def get_len_counter(self):
        self.ltimer = 0x100 - self.reg_timer.value

    def update(self, regnum):
        if regnum == 0:
            self.get_DAC()
        elif regnum == 1:
            self.get_len_counter()
        elif regnum == 2:
            self.get_volume()
        elif regnum == 3:
            self.get_period_step()
        elif regnum == 4:
            self.get_period_step()
            self.get_trigger()

    def trigger(self):
        if not self.DAC_on():
            return
        self.active = True
        master = self.memctl.io_registers[0xFF26].value
        self.memctl.io_registers[0xFF26].value = BO.set_nth_bit(master, 2)
        if self.ltimer == 0:
            self.ltimer = 0x100

    def DAC_on(self):
        return self.reg_DAC_en.value >> 7 & 1

    def turn_off(self):
        master = self.memctl.io_registers[0xFF26].value
        new_master = BO.res_nth_bit(master, 2)
        self.memctl.io_registers[0xFF26].value = new_master
        self.active = False


class GBNoiseChannel:
    def __init__(self, memctl):
        self.memctl = memctl
        self.get_registers()
        self.get_volume()
        self.get_len_counter()
        self.lfsr = 0
        self.sample_accumulator = 0

        self.internal_timer = 0
        self.get_shift_freq()
        self.env_timer = 0
        self.active = False

        self.shifted = 0

    def get_registers(self):
        self.reg_timer = self.memctl.io_registers[0xFF20]
        self.reg_vol_env = self.memctl.io_registers[0xFF21]
        self.reg_randomness = self.memctl.io_registers[0xFF22]
        self.reg_ctl = self.memctl.io_registers[0xFF23]

    def get_volume(self):
        self.volume = (self.reg_vol_env.value >> 4) & 0xF

    def set_volume(self, new_volume):
        self.volume = min(max(0, new_volume), 0xF)

    def shift(self, short_mode):
        # Tap bit 0 and 1
        feedback = ~(self.lfsr ^ (self.lfsr >> 1)) & 1
        # shift
        self.lfsr = (feedback << 14) | (self.lfsr >> 1)
        if short_mode:
            # tap bit 7 as well if short mode
            self.lfsr = (self.lfsr & ~0x40) | (feedback << 6)
        sample = self.lfsr & 1
        return sample

    def get_shift_freq(self):
        rand_clk = self.reg_randomness.value
        clk_div = rand_clk & 7
        clk_div = clk_div if clk_div != 0 else 0.5
        clk_shift = (rand_clk >> 4) & 0xF
        self.shift_freq = 0x40000 / (clk_div * (1 << clk_shift))
        self.timer_period = int(MASTER_CLK // self.shift_freq)
        self.internal_timer %= self.timer_period

    def accumulate_for(self, cycles):
        short_mode = self.reg_randomness.value >> 3 & 1
        init_rem = self.timer_period - self.internal_timer
        if init_rem >= cycles:
            self.sample_accumulator += self.shifted * cycles * self.volume
            self.internal_timer = (self.internal_timer + cycles) % self.timer_period
            if init_rem == cycles:
                self.shifted = self.shift(short_mode)
            return
        else:
            self.sample_accumulator += self.shifted * init_rem * self.volume
            self.shifted = self.shift(short_mode)

        cycles_rem = cycles - init_rem
        shift_periods, final_rem = divmod(cycles_rem, self.timer_period)
        for _ in range(shift_periods):
            self.sample_accumulator += self.shifted * self.timer_period * self.volume
            self.shifted = self.shift(short_mode)

        self.sample_accumulator += self.shifted * final_rem * self.volume
        self.internal_timer = final_rem

    def accumulate_silence(self, cycles):
        self.sample_accumulator += 7.5 * cycles

    def trigger(self):
        if not self.DAC_on():
            return
        self.active = True
        self.get_volume()
        # reset the lfst to 0 (using XNOR)
        self.lfsr = 0

        self.internal_timer = 0
        self.shifted = 0

        self.env_timer = (self.reg_vol_env.value & 7) or 8
        if self.ltimer == 0:
            self.ltimer = 0x40

    def get_trigger(self):
        if self.reg_ctl.value >> 7 & 1:
            self.trigger()

    def DAC_on(self):
        return self.reg_vol_env.value & 0xF8 != 0

    def turn_off(self):
        master = self.memctl.io_registers[0xFF26].value
        new_master = BO.res_nth_bit(master, 3)
        self.memctl.io_registers[0xFF26].value = new_master
        self.active = False

    def get_DAC(self):
        if not self.DAC_on():
            self.turn_off()

    def get_len_counter(self):
        self.ltimer = 0x40 - (self.reg_timer.value & 0x3F)

    def update(self, regnum):
        if regnum == 1:
            self.get_len_counter()
        elif regnum == 2:
            self.get_DAC()
        elif regnum == 3:
            self.get_shift_freq()
        elif regnum == 4:
            self.get_trigger()


class GbAPU:
    def __init__(self, memctl: GBMemoryController):
        # placeholder
        self.master_volume = 1
        #
        self.dots = 0
        self.memctl = memctl
        self.gb = self.memctl.gameboy
        self.reg_master = memctl.io_registers[0xFF26]
        self.reg_panning = memctl.io_registers[0xFF25]
        self.init_buffers()
        self.init_channels()
        self.samples_sec = 0
        self.samples = 0
        self.ring = 0
        self.accm = 95

        self.streamer = GbAudioStreamer(self, self.buffers)

    def audio_on(self):
        return (self.reg_master.value >> 7) & 1

    def get_active(self):
        active = self.reg_master.value & 0x0F
        return active

    def init_buffers(self):
        self.buffer_size = int(PCM_SAMPLE_RATE * BUFFER_UPDATE_TIME)
        self.rbuffer1 = bytearray(self.buffer_size)
        self.rbuffer2 = bytearray(self.buffer_size)
        self.rbuffer3 = bytearray(self.buffer_size)
        self.buffers = (self.rbuffer1, self.rbuffer2, self.rbuffer3)
        self.bufftotsize = (self.buffer_size * 3)

    def init_channels(self):
        self.ch1 = GBChannel1(self.memctl)
        self.ch2 = GBChannel2(self.memctl)
        self.ch3 = GBChannel3(self.memctl)
        self.ch4 = GBNoiseChannel(self.memctl)
        self.gb_channels = [self.ch1, self.ch2, self.ch3, self.ch4]

    def mix(self, ch1, ch2, ch3, ch4):
        mixed = (ch1 + ch2 + ch3 + ch4) / 4
        # convert to 8 bit unsigned audio
        return int(17 * mixed * self.master_volume) & 0xFF
        #

    def tick_channel_envelope(self, ch):
        env_ctl = ch.reg_vol_env.value
        env_dir = env_ctl >> 3 & 1
        ch.env_timer -= 1
        if ch.env_timer == 0:
            env_pace = env_ctl & 7
            if env_pace:
                if env_dir:
                    ch.set_volume(ch.volume + 1)
                else:
                    ch.set_volume(ch.volume - 1)
            # reset envelope timer to pace
            ch.env_timer = env_pace or 8

    def handle_envelope(self):
        self.tick_channel_envelope(self.ch1)
        self.tick_channel_envelope(self.ch2)
        self.tick_channel_envelope(self.ch4)

    # frequency sweep
    def handle_sweep(self):
        sweep_ctl = self.ch1.reg_sweep.value
        sweep_dir = sweep_ctl >> 3 & 1
        sweep_pace = sweep_ctl >> 4 & 7
        if sweep_pace == 0:
            # sweep iterations are disabled
            return
        self.ch1.sweep_timer -= 1
        step = sweep_ctl & 0x7
        dfreq = self.ch1.shadow >> step
        if self.ch1.sweep_timer == 0:
            # reset sweep timer
            self.ch1.sweep_timer = sweep_pace
            #
            if sweep_dir:
                self.ch1.shadow -= dfreq
            else:
                self.ch1.shadow += dfreq
        new_pval = self.ch1.shadow
        if new_pval > 0x7FF:
            # period overflow
            self.ch1.turn_off()
            return
        # update pulse channel period
        self.ch1.pw.set_period((2048 - new_pval) << 5)
        #
        self.ch1.reg_period_lo.value = new_pval & 0xFF
        val = self.ch1.reg_hi_ctl.value
        self.ch1.reg_hi_ctl.value = (val & 0xF8) | ((new_pval >> 8) & 0x07)

    def handle_len_counters(self):
        if self.ch1.reg_hi_ctl.value & 0x40:
            # channel 1 length counter enabled
            if self.ch1.ltimer != 0:
                self.ch1.ltimer -= 1
                if self.ch1.ltimer == 0:
                    self.ch1.turn_off()
        if self.ch2.reg_hi_ctl.value & 0x40:
            if self.ch2.ltimer != 0:
                self.ch2.ltimer -= 1
                if self.ch2.ltimer == 0:
                    self.ch2.turn_off()
        if self.ch3.reg_hi_ctl.value & 0x40:
            if self.ch3.ltimer != 0:
                self.ch3.ltimer -= 1
                if self.ch3.ltimer == 0:
                    self.ch3.turn_off()

        if self.ch4.reg_ctl.value & 0x40:
            if self.ch4.ltimer != 0:
                self.ch4.ltimer -= 1
                if self.ch4.ltimer == 0:
                    self.ch4.turn_off()

    def emit_PCM_sample(self, buffer_idx):
        # average channel samples over 95 dots
        ch1avg = self.ch1.sample_accumulator / self.accm
        ch2avg = self.ch2.sample_accumulator / self.accm
        ch3avg = self.ch3.sample_accumulator / self.accm
        ch4avg = self.ch4.sample_accumulator / self.accm
        #
        # reset accumulators
        self.ch1.sample_accumulator = 0
        self.ch2.sample_accumulator = 0
        self.ch3.sample_accumulator = 0
        self.ch4.sample_accumulator = 0
        #
        mixed = self.mix(ch1avg, ch2avg, ch3avg, ch4avg)
        self.buffers[buffer_idx][self.ring % self.buffer_size] = mixed
        self.ring = (self.ring + 1) % self.bufftotsize

        self.samples_sec += 1
        if self.samples_sec == PCM_SAMPLE_RATE:
            self.samples_sec = 0
            self.dots = 0
            self.accm = MASTER_CLK // PCM_SAMPLE_RATE
            return
        remaining_pcm = PCM_SAMPLE_RATE - self.samples_sec
        remaining_cycles = MASTER_CLK - self.dots
        self.accm = remaining_cycles // remaining_pcm

    def accumulate_samples(self, cycles):
        if self.ch1.active:
            # channel 1 is active
            self.ch1.accumulate_for(cycles)
        # channel 1's DAC is off
        elif self.ch1.reg_vol_env.value & 0xF8 == 0:
            # accumulate analog silence
            self.ch1.accumulate_silence(cycles)

        if self.ch2.active:
            self.ch2.accumulate_for(cycles)
        elif self.ch2.reg_vol_env.value & 0xF8 == 0:
            self.ch2.accumulate_silence(cycles)

        if self.ch3.active:
            self.ch3.accumulate_for(cycles)
        elif self.ch3.reg_DAC_en.value >> 7 & 1 == 0:
            self.ch3.accumulate_silence(cycles)

        if self.ch4.active:
            self.ch4.accumulate_for(cycles)
        elif self.ch4.reg_vol_env.value & 0xF8 == 0:
            self.ch4.accumulate_silence(cycles)

    def tick_cycles(self, cycles):
        while cycles > 0:
            dots_until_sample = self.accm - self.samples
            dots_until_sweep = SWEEP_SEQ - self.dots % SWEEP_SEQ
            dots_until_env = ENV_SEQ - self.dots % ENV_SEQ
            dots_until_counter = COUNTER_SEQ - self.dots % COUNTER_SEQ
            chunk = min(
                cycles,
                dots_until_sample,
                dots_until_sweep,
                dots_until_env,
                dots_until_counter,
            )
            self.accumulate_samples(chunk)
            self.samples += chunk
            cycles -= chunk
            self.dots = (self.dots + chunk) % MASTER_CLK
            if self.samples == self.accm:
                buffer_idx = self.ring // self.buffer_size
                self.emit_PCM_sample(buffer_idx)
                self.streamer.handle_buffer_boundary()
                self.samples = 0
            if chunk == dots_until_sweep:
                self.handle_sweep()
            if chunk == dots_until_env:
                self.handle_envelope()
            if chunk == dots_until_counter:
                self.handle_len_counters()

    def reset(self):
        self.init_buffers()
        self.init_channels()
        self.streamer = GbAudioStreamer(self, self.buffers)
        self.samples_sec = 0
        self.samples = 0
        self.ring = 0
        self.accm = 95


class GbAudioStreamer:
    def __init__(self, APU: GbAPU, buffers: tuple[bytearray]):
        self.APU = APU
        self.buffers = buffers
        self.buffer_size = self.APU.buffer_size
        self.double_buffsize = self.buffer_size * 2
        if len(self.buffers) != 3:
            raise AttributeError(f"{self} object uses exactly 3 buffers.")
        self.pgchannel = pygame.mixer.Channel(0)

    def handle_buffer_boundary(self):
        if self.APU.ring == self.buffer_size:
            snd_portion = pygame.mixer.Sound(self.buffers[0])
            self.pgchannel.queue(snd_portion)

        elif self.APU.ring == self.double_buffsize:
            snd_portion = pygame.mixer.Sound(self.buffers[1])
            self.pgchannel.queue(snd_portion)

        elif self.APU.ring == 0:
            snd_portion = pygame.mixer.Sound(self.buffers[2])
            self.pgchannel.queue(snd_portion)

