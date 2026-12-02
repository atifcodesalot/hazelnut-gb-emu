from .memory import GBMemoryController, CgbMemoryController
from .auxiliary import ByteOperator as BO, string_to_rgb as s2rgb
import pygame
from . import GB_LCD_RES, GB_LCD_OFF, GB_LCD_PALETTE

GB_LCD_PALETTE_rgb = [s2rgb(c) for c in GB_LCD_PALETTE]


# PPU code for hazelnut-gb-emu

# this module is intentionally non-modular
# to save from function call overheads
#


class GbPPU:
    def __init__(self, memctl: GBMemoryController):
        self.memctl = memctl
        self.vram = self.memctl.vram
        self.dots = 0

        self.init_surf()

        # sprites that are obtained from previous OAM scan
        self.sprites = []
        self.sprite_rows = []
        #

        self.mode = None

        self.window_internal_counter = 0

        # for cacheing per scanline
        self.bg_palette = []
        self.obj0_palette = []
        self.obj1_palette = []
        ##

        self.sp_winner_cache = []

    def init_surf(self):
        self.buffer = bytearray(
                [
                    0,
                ]
                * GB_LCD_RES[0]
                * GB_LCD_RES[1]
            )
        
        self.pgdisplay = pygame.image.frombuffer(self.buffer, GB_LCD_RES, "P")
        for i in range(4):
            self.pgdisplay.set_palette_at(i, GB_LCD_PALETTE_rgb[i])

    def get_color_palette(self, palette_reg):
        return [(palette_reg >> s) & 0b11 for s in range(0, 8, 2)]

    def get_static_tile(self, lcdc, px, py, map_start):
        lcdc_4 = lcdc >> 4 & 1
        index = self.vram.array[map_start + (py >> 3) * 32 + (px >> 3)]
        offset = 0x0000 if lcdc_4 else 0x1000
        tile_offset = (
            offset + index * 16
            if lcdc_4
            else offset + BO.byte_twos_complement(index) * 16
        )
        final_offset = tile_offset + (py % 8) * 2
        return self.vram.get_block_at(final_offset, 2)

    def get_context(self):
        # return PPU related context
        palette_reg = self.memctl.io_registers[0xFF47]
        scx = self.memctl.io_registers[0xFF43]
        scy = self.memctl.io_registers[0xFF42]
        ly = self.memctl.io_registers[0xFF44]
        lyc = self.memctl.io_registers[0xFF45]
        lcd_control = self.memctl.io_registers[0xFF40]
        return palette_reg, (scx, scy), (ly, lyc), lcd_control

    def enter_VBLANK(self):
        self.window_internal_counter = 0
        self.mode = 1
        # edit the STAT register's 2 bits to be mode 1
        STAT = self.memctl.io_registers[0xFF41]
        new_STAT = BO.set_nth_bit(STAT, 0)
        new_STAT = BO.res_nth_bit(new_STAT, 1)
        self.memctl.io_registers[0xFF41] = new_STAT
        # request VBlank interrupt
        new_if = self.memctl.io_registers[0xFF0F]
        new_if |= 1
        self.memctl.io_registers[0xFF0F] = new_if
        # # #
        # request VBlank stat int, different from the above interrupt line
        if (STAT >> 4) & 1:
            self.request_STAT_int()

    def is_VBLANK_scan(self, ly):
        return 144 <= ly <= 153

    def request_STAT_int(self):
        IF = self.memctl.io_registers[0xFF0F]
        new_IF = BO.set_nth_bit(IF, 1)
        self.memctl.io_registers[0xFF0F] = new_IF

    def handle_LY_compare(self):
        ly = self.memctl.io_registers[0xFF44]
        lyc = self.memctl.io_registers[0xFF45]
        STAT = self.memctl.io_registers[0xFF41]
        if ly == lyc and not STAT >> 2 & 1:
            if STAT >> 6 & 1:
                self.request_STAT_int()
            new_STAT = BO.set_nth_bit(STAT, 2)
            self.memctl.io_registers[0xFF41] = new_STAT
        elif ly != lyc:
            # clear if STAT's lyc == ly bit was true
            if STAT >> 2 & 1:
                new_STAT = BO.res_nth_bit(STAT, 2)
                self.memctl.io_registers[0xFF41] = new_STAT

    def enter_OAM(self):
        self.mode = 2
        # edit the STAT register's 2 bits to be mode 2
        STAT = self.memctl.io_registers[0xFF41]
        new_STAT = BO.res_nth_bit(STAT, 0)
        new_STAT = BO.set_nth_bit(new_STAT, 1)
        if (STAT >> 5) & 1:
            # oam mode stat int
            self.request_STAT_int()
        self.memctl.io_registers[0xFF41] = new_STAT

        # clear sprites from previous scanline
        self.sprites.clear()
        self.sprite_rows.clear()

    def enter_HBLANK(self):
        self.mode = 0
        # edit the STAT register's 2 bits to be mode 0
        STAT = self.memctl.io_registers[0xFF41]
        new_STAT = BO.res_nth_bit(STAT, 0)
        new_STAT = BO.res_nth_bit(new_STAT, 1)
        if (STAT >> 3) & 1:
            # hblank stat int
            self.request_STAT_int()
        self.memctl.io_registers[0xFF41] = new_STAT

    def enter_drawing_mode(self):
        self.mode = 3
        # edit the STAT register's 2 bits to be mode 3
        STAT = self.memctl.io_registers[0xFF41]
        new_STAT = BO.set_nth_bit(STAT, 0)
        new_STAT = BO.set_nth_bit(new_STAT, 1)
        self.memctl.io_registers[0xFF41] = new_STAT

        lcdc = self.memctl.io_registers[0xFF40]
        ly = self.memctl.io_registers[0xFF44]
        sprite_height = 16 if lcdc >> 2 & 1 else 8
        self.cache_sprite_rows(sprite_height, ly)
        self.cache_sprite_winners()

    def mix(self, st_px, sp_px, sp_obj):
        if sp_obj is None or sp_px == 0:
            if st_px:
                final_shade = self.bg_palette[st_px]
            else:
                # if bg is also none, meaning bg and window is disabled (lcdc bit 0 is False)
                final_shade = self.bg_palette[0]
            return final_shade
        # if there is a non-transparent sprite pixel
        sp_plt = self.obj1_palette if (sp_obj[3] >> 4 & 1) else self.obj0_palette
        obj_priority = sp_obj[3] >> 7 & 1
        # if priority bit is 0, then obj has priority over bg or window pxels
        if not obj_priority:
            final_shade = sp_plt[sp_px]
        else:
            if st_px:
                final_shade = self.bg_palette[st_px]
            else:
                final_shade = sp_plt[sp_px]
        return final_shade

    def get_BG_pixels(self, lcdc, bgx, bgy, map_start_bg):
        BG_row = self.get_static_tile(lcdc, bgx, bgy, map_start_bg)
        return [
            (((BG_row[1] >> bit) & 1) << 1) | ((BG_row[0] >> bit) & 1)
            for bit in range(7, -1, -1)
        ]

    def get_W_pixels(self, lcdc, lwx, map_start_window):
        W_row = self.get_static_tile(
            lcdc, lwx, self.window_internal_counter, map_start_window
        )
        return [
            (((W_row[1] >> bit) & 1) << 1) | ((W_row[0] >> bit) & 1)
            for bit in range(7, -1, -1)
        ]

    def get_palettes(self, st_palette_reg):
        self.bg_palette = self.get_color_palette(st_palette_reg)
        self.obj0_palette = self.get_color_palette(self.memctl.io_registers[0xFF48])
        self.obj1_palette = self.get_color_palette(self.memctl.io_registers[0xFF49])

    def drawing_mode(self, ctx):
        # todo: please refactor this function
        self.enter_drawing_mode()
        st_palette_reg, (scx, scy), (SCAN_y, _), lcdc = ctx
        self.get_palettes(st_palette_reg)

        wy, wx = self.memctl.io_registers[0xFF4A], self.memctl.io_registers[0xFF4B]

        bgy = (SCAN_y + scy) & 0xFF
        lwy = SCAN_y - wy
        map_start_bg = 0x1C00 if lcdc >> 3 & 1 else 0x1800
        map_start_window = 0x1C00 if lcdc >> 6 & 1 else 0x1800

        window_was_visible = False
        row_n = GB_LCD_RES[0] * SCAN_y
        static_enable = lcdc & 1

        for SCAN_x in range(GB_LCD_RES[0]):
            # compute local background and window pixel coordinates
            lwx = SCAN_x - wx + 7
            bgx = (scx + SCAN_x) & 0xFF
            bg_offset = bgx % 8
            w_offset = lwx % 8
            #

            # if new bg row needs to be fetched
            if SCAN_x == 0 or bg_offset == 0:
                BG_pixels = self.get_BG_pixels(lcdc, bgx, bgy, map_start_bg)

            # get background pixel from offset
            BG_pixel = BG_pixels[bg_offset]

            window_active = (lcdc >> 5 & 1) and lwy >= 0 and lwx >= 0 and static_enable
            if window_active:
                first_window_pixel = not window_was_visible
                window_was_visible = True
                # if new window row needs to be fetched
                if w_offset == 0 or first_window_pixel:
                    W_pixels = self.get_W_pixels(lcdc, lwx, map_start_window)

                W_pixel = W_pixels[w_offset]

            # either BG or Window pixel
            if static_enable:
                st_pixel = BG_pixel if not window_active else W_pixel
            else:
                st_pixel = None

            # call sprite pixel function only if there are sprites
            # and if lcdc NOW enables objects
            if self.sp_winner_cache[SCAN_x] and (lcdc >> 1) & 1:
                sp_px, sr = self.sp_winner_cache[SCAN_x]
            else:
                sp_px = sr = None

            shade = self.mix(st_pixel, sp_px, sr)

            # set final shade on buffer
            self.buffer[row_n + SCAN_x] = shade

        if window_was_visible:
            self.window_internal_counter += 1

        self.dots += 172

    def OAM_scan(self, ctx):
        _, (_, _), (ly, _), lcdc = ctx
        self.enter_OAM()
        lcdc_2 = lcdc >> 2 & 1
        for i in range(0, 160, 4):
            sr = self.memctl.OAM[i : i + 4]
            sprite_height = 16 if lcdc_2 else 8
            # this sprite's lines intersect with current scanline
            if sr[0] - 16 <= ly < sr[0] - 16 + sprite_height:
                self.sprites.append(sr)

        # only 10 sprites max for each scanline
        # sort based on x coordinates
        self.sprites = sorted(self.sprites[:10], key=lambda sr: sr[1])

        self.dots += 80

    def cache_sprite_rows(self, sprite_height, py):
        for sr in self.sprites:
            sy = sr[0] - 16
            ti = sr[2]
            info = sr[3]

            rpy = py - sy

            # handle Y flip
            if info & 0x40:
                rpy = sprite_height - 1 - rpy

            if sprite_height == 16:
                ti &= 0xFE

                if rpy >= 8:
                    ti += 1
                    rpy -= 8

            row = self.vram.get_block_at(ti * 16 + 2 * rpy, 2)

            self.sprite_rows.append(
                [BO.get_pixel_2bpp(row[0], row[1], i) for i in range(8)]
            )

    def cache_sprite_winners(self):
        self.sp_winner_cache = [
            None,
        ] * 160
        for i, sr in enumerate(self.sprites):
            xflip = (sr[3] >> 5) & 1
            sx = sr[1] - 8
            row = self.sprite_rows[i]
            for j in range(8):
                scan = sx + j
                if not (GB_LCD_RES[0] > scan >= 0):
                    continue
                old = self.sp_winner_cache[scan]
                # if no sprite that has higher priority,
                # occupied this pixel before
                if old is None:
                    # account for x flip
                    px = row[7 - j] if xflip else row[j]
                    # if pixel is not transparent
                    if px != 0:
                        self.sp_winner_cache[scan] = (px, sr)

    def HBLANK_mode(self):
        self.enter_HBLANK()
        self.dots += 204

    def handle_VBLANK(self, dots):
        self.dots += dots
        self.inc_ly()
        self.handle_LY_compare()

    def inc_ly(self):
        ly = self.memctl.io_registers[0xFF44]
        self.memctl.io_registers[0xFF44] = (ly + 1) % 154

    def disable(self):
        self.pgdisplay.fill(GB_LCD_OFF)
        # reset ly
        self.memctl.io_registers[0xFF44] = 0
        # set mode to 0 by modifying STAT
        self.memctl.io_registers[0xFF41] &= 0xFC
        self.dots = 0

    def reset(self):
        self.disable()

        # point vram to cleared vram
        self.vram = self.memctl.vram
        #

        # clear caches and palettes
        self.sprites.clear()
        self.sprite_rows.clear()

        self.bg_palette.clear()
        self.obj0_palette.clear()
        self.obj1_palette.clear()
        self.sp_winner_cache.clear()

        self.window_internal_counter = 0

    def __getstate__(self):
        state_dict = self.__dict__.copy()
        del state_dict["pgdisplay"]
        return state_dict
    
    def __setstate__(self, state):
        self.__dict__.update(state)
        # init unpicklable objects
        self.init_surf()


class CgbPPU(GbPPU):
    def __init__(self, memctl: CgbMemoryController, DMG_compat=False):
        super().__init__(memctl)

        self.obj_palette_ram = self.memctl.obj_palette_ram
        self.bg_palette_ram = self.memctl.bg_palette_ram

        self.DMG_compat = DMG_compat

    def init_surf(self):
        self.rgb555_masks = (0x001F, 0x03E0, 0x7C00, 0x0000)
        self.pgdisplay = pygame.Surface(GB_LCD_RES, depth=15, masks=self.rgb555_masks)
        self.proxy = self.pgdisplay.get_view("0")
        self.buffer = bytearray(GB_LCD_RES[0] * GB_LCD_RES[1] * 2)

    # will be called per scanline
    def cache_tile_attrs(self, SCAN_y, scy, map_start_bg, map_start_win):
        # bank 1 0x1800
        tmy = ((SCAN_y + scy) & 0xFF) >> 3
        bg_attr_off = map_start_bg + 0x2000
        win_attr_off = map_start_win + 0x2000
        self.bg_attrs = self.vram.get_block_at(bg_attr_off + tmy * 32, 32)
        winy = self.window_internal_counter
        self.win_attrs = self.vram.get_block_at(win_attr_off + (winy >> 3) * 32, 32)

    def get_static_tile(self, lcdc, px, py, map_start, attr):
        if self.DMG_compat:
            return GbPPU.get_static_tile(self, lcdc, px, py, map_start)
        lcdc_4 = lcdc >> 4 & 1
        index = self.vram.array[map_start + (py >> 3) * 32 + (px >> 3)]
        offset = 0x0000 if lcdc_4 else 0x1000
        tile_offset = (
            offset + index * 16
            if lcdc_4
            else offset + BO.byte_twos_complement(index) * 16
        )

        bank = attr >> 3 & 1
        yflip = attr >> 6 & 1

        tile_offset += bank * 0x2000
        # account for tile y flip
        row_offset = py % 8 if not yflip else 7 - (py % 8)
        #
        final_offset = tile_offset + row_offset * 2  # add row offset
        block = self.vram.get_block_at(final_offset, 2)

        return block

    def get_static_pixels(self, lcdc, bgx, bgy, map_start, attr):
        BG_row = self.get_static_tile(lcdc, bgx, bgy, map_start, attr)
        xflip = attr >> 5 & 1
        # account for tile x flip
        if not self.DMG_compat and xflip:
            return [
                (((BG_row[1] >> bit) & 1) << 1) | ((BG_row[0] >> bit) & 1)
                for bit in range(8)
            ]
        else:
            return [
                (((BG_row[1] >> bit) & 1) << 1) | ((BG_row[0] >> bit) & 1)
                for bit in range(7, -1, -1)
            ]

    def cache_sprite_rows(self, sprite_height, py):
        for sr in self.sprites:
            sy = sr[0] - 16
            ti = sr[2]
            info = sr[3]

            rpy = py - sy

            # handle Y flip
            if info & 0x40:
                rpy = sprite_height - 1 - rpy

            if sprite_height == 16:
                ti &= 0xFE

                if rpy >= 8:
                    ti += 1
                    rpy -= 8

            # no vram banks in DMG
            bank = 0 if self.DMG_compat else info >> 3 & 1
            row = self.vram.get_block_at(bank * 0x2000 + ti * 16 + 2 * rpy, 2)

            self.sprite_rows.append(
                [BO.get_pixel_2bpp(row[0], row[1], i) for i in range(8)]
            )

    def OAM_scan(self, ctx):
        _, (_, _), (ly, _), lcdc = ctx
        self.enter_OAM()
        lcdc_2 = lcdc >> 2 & 1
        for i in range(0, 160, 4):
            sr = self.memctl.OAM[i : i + 4]
            sprite_height = 16 if lcdc_2 else 8
            # this sprite's lines intersect with current scanline
            if sr[0] - 16 <= ly < sr[0] - 16 + sprite_height:
                self.sprites.append(sr)

        # only 10 sprites max for each scanline
        # sort based on x coordinates if OPRI LSB is 1
        self.sprites = self.sprites[:10]
        if self.memctl.io_registers[0xFF6C] & 1:
            # if in compat mode
            self.sprites = sorted(self.sprites, key=lambda sr: sr[1])
        # else: gbc sorts based on memory location
        # so already sorted for gbc

        self.dots += 80

    def mix(self, st_px, sp_px, sp_obj, st_pal, sp_pal, st_pri, lcdc_0):
        if sp_obj and sp_px != 0:
            # if there is a non-transparent sprite pixel
            obj_pri = sp_obj[3] >> 7 & 1
            if st_px == 0:
                return sp_pal[sp_px * 2 + 1], sp_pal[sp_px * 2]
            elif not lcdc_0:
                return sp_pal[sp_px * 2 + 1], sp_pal[sp_px * 2]
            elif not (obj_pri or st_pri):
                return sp_pal[sp_px * 2 + 1], sp_pal[sp_px * 2]
            else:
                return st_pal[st_px * 2 + 1], st_pal[st_px * 2]

        else:
            # no sprite pixel to compete with static pixel
            return st_pal[st_px * 2 + 1], st_pal[st_px * 2]

    def drawing_mode(self, ctx):
        if self.DMG_compat:
            return self.drawing_mode_legacy(ctx)
        self.enter_drawing_mode()
        _, (scx, scy), (SCAN_y, _), lcdc = ctx
        map_start_bg = 0x1C00 if lcdc >> 3 & 1 else 0x1800
        map_start_window = 0x1C00 if lcdc >> 6 & 1 else 0x1800
        self.cache_tile_attrs(SCAN_y, scy, map_start_bg, map_start_window)

        wy, wx = self.memctl.io_registers[0xFF4A], self.memctl.io_registers[0xFF4B]

        bgy = (SCAN_y + scy) & 0xFF
        lwy = SCAN_y - wy

        lcdc_0 = lcdc & 1

        window_was_visible = False
        row_n = GB_LCD_RES[0] * SCAN_y

        for SCAN_x in range(GB_LCD_RES[0]):
            # compute local background and window pixel coordinates
            lwx = SCAN_x - wx + 7
            bgx = (scx + SCAN_x) & 0xFF
            bg_offset = bgx & 7  # bgx % 8
            w_offset = lwx & 7  # lwx % 8
            #

            # if new bg row, palette needs to be fetched
            if SCAN_x == 0 or bg_offset == 0:
                BG_attr = self.bg_attrs[bgx >> 3]
                palindex = BG_attr & 7
                BG_pal = self.memctl.bg_palette_ram.get_block_at(palindex * 8, 8)
                BG_pixels = self.get_static_pixels(
                    lcdc, bgx, bgy, map_start_bg, BG_attr
                )

            # get background pixel from offset
            BG_pixel = BG_pixels[bg_offset]

            window_active = (lcdc >> 5 & 1) and lwy >= 0 and lwx >= 0
            if window_active:
                first_window_pixel = not window_was_visible
                window_was_visible = True
                # if new window row needs to be fetched
                if w_offset == 0 or first_window_pixel:
                    W_attr = self.win_attrs[lwx >> 3]
                    palindex = W_attr & 7
                    W_pal = self.bg_palette_ram.get_block_at(palindex * 8, 8)
                    W_pixels = self.get_static_pixels(
                        lcdc,
                        lwx,
                        self.window_internal_counter,
                        map_start_window,
                        W_attr,
                    )

                W_pixel = W_pixels[w_offset]

            # either BG or Window pixel
            if window_active:
                st_pixel = W_pixel
                st_pal = W_pal
                st_pri = W_attr >> 7 & 1
            else:
                st_pixel = BG_pixel
                st_pal = BG_pal
                st_pri = BG_attr >> 7 & 1

            # call sprite pixel function only if there are sprites
            # and if lcdc NOW enables objects
            if self.sp_winner_cache[SCAN_x] and (lcdc >> 1) & 1:
                sp_px, sr = self.sp_winner_cache[SCAN_x]
                palindex = sr[3] & 7
                sp_pal = self.obj_palette_ram.get_block_at(palindex * 8, 8)
            else:
                sp_px = sr = sp_pal = None

            color = self.mix(st_pixel, sp_px, sr, st_pal, sp_pal, st_pri, lcdc_0)

            # set final color on buffer
            self.buffer[(row_n + SCAN_x) * 2] = color[1]
            self.buffer[(row_n + SCAN_x) * 2 + 1] = color[0]

        if window_was_visible:
            self.window_internal_counter += 1

        self.dots += 172

    def drawing_mode_legacy(self, ctx):
        self.enter_drawing_mode()
        st_palette_reg, (scx, scy), (SCAN_y, _), lcdc = ctx
        GbPPU.get_palettes(self, st_palette_reg)

        wy, wx = self.memctl.io_registers[0xFF4A], self.memctl.io_registers[0xFF4B]

        bgy = (SCAN_y + scy) & 0xFF
        lwy = SCAN_y - wy
        map_start_bg = 0x1C00 if lcdc >> 3 & 1 else 0x1800
        map_start_window = 0x1C00 if lcdc >> 6 & 1 else 0x1800

        window_was_visible = False
        row_n = GB_LCD_RES[0] * SCAN_y
        static_enable = lcdc & 1

        for SCAN_x in range(GB_LCD_RES[0]):
            # compute local background and window pixel coordinates
            lwx = SCAN_x - wx + 7
            bgx = (scx + SCAN_x) & 0xFF
            bg_offset = bgx % 8
            w_offset = lwx % 8
            #

            # if new bg row needs to be fetched
            if SCAN_x == 0 or bg_offset == 0:
                BG_pixels = BG_pixels = self.get_static_pixels(
                    lcdc, bgx, bgy, map_start_bg, -1
                )

            # get background pixel from offset
            BG_pixel = BG_pixels[bg_offset]

            window_active = (lcdc >> 5 & 1) and lwy >= 0 and lwx >= 0 and static_enable
            if window_active:
                first_window_pixel = not window_was_visible
                window_was_visible = True
                # if new window row needs to be fetched
                if w_offset == 0 or first_window_pixel:
                    W_pixels = self.get_static_pixels(
                        lcdc,
                        lwx,
                        self.window_internal_counter,
                        map_start_window,
                        -1,
                    )

                W_pixel = W_pixels[w_offset]

            # either BG or Window pixel
            if static_enable:
                st_pixel = BG_pixel if not window_active else W_pixel
            else:
                st_pixel = None

            if self.sp_winner_cache[SCAN_x] and (lcdc >> 1) & 1:
                sp_px, sr = self.sp_winner_cache[SCAN_x]
            else:
                sp_px = sr = None

            color = self.mix_legacy(st_pixel, sp_px, sr)

            # set final color on buffer
            self.buffer[(row_n + SCAN_x) * 2] = color[1]
            self.buffer[(row_n + SCAN_x) * 2 + 1] = color[0]

        if window_was_visible:
            self.window_internal_counter += 1

        self.dots += 172

    def mix_legacy(self, st_px, sp_px, sp_obj):
        if sp_obj is None or sp_px == 0:
            if st_px:
                shade = self.bg_palette[st_px]
            else:
                shade = self.bg_palette[0]

            color = (
                self.bg_palette_ram.array[shade * 2 + 1],
                self.bg_palette_ram.array[shade * 2],
            )
            return color
        sp_plt = self.obj1_palette if (sp_obj[3] >> 4 & 1) else self.obj0_palette
        palindex = 0 if sp_plt is self.obj0_palette else 1
        obj_priority = sp_obj[3] >> 7 & 1
        if not obj_priority:
            shade = sp_plt[sp_px]
            color = (
                self.obj_palette_ram.array[palindex * 8 + shade * 2 + 1],
                self.obj_palette_ram.array[palindex * 8 + shade * 2],
            )
        else:
            if st_px:
                shade = self.bg_palette[st_px]
                color = (
                    self.bg_palette_ram.array[shade * 2 + 1],
                    self.bg_palette_ram.array[shade * 2],
                )
            else:
                shade = sp_plt[sp_px]
                color = (
                    self.obj_palette_ram.array[palindex * 8 + shade * 2 + 1],
                    self.obj_palette_ram.array[palindex * 8 + shade * 2],
                )
        return color

    def flip(self):
        self.proxy.write(bytes(self.buffer))

    def __getstate__(self):
        state_dict = self.__dict__.copy()
        del state_dict["pgdisplay"]
        del state_dict["proxy"]
        return state_dict
