import tkinter as tk
from tkinter import ttk, colorchooser, filedialog
from hazelnut_gb_emu.emu_core.auxiliary import string_to_rgb as s2rgb
from hazelnut_gb_emu.emu_core import GB_LCD_PALETTE, __version__
from .session import *
from .linkcable import *

import multiprocessing as mp
import platform
import subprocess
import webbrowser
import shutil
import os

try:
    mp.set_start_method("spawn")
except RuntimeError:
    pass


WEB_ROM = "https://www.romsgames.net/roms/gameboy/"


class hazelGUI:
    def __init__(self, runtime, size: tuple):
        self.runtime = runtime
        self.size = size

        self.gbscale = 1
        self.gbc = False
        self.snd_enabled = True
        self.init_root()
        self.init_select_rom_btn()
        self.curent_session = None

        self.dmg_palette = list(GB_LCD_PALETTE)
        # self.init_instructions()
        self.init_options()
        self.init_utilities()

    def show_folder(self, path):
        system = platform.system()
        if system == "Windows":
            os.startfile(path)
        elif system == "Darwin":
            subprocess.run(["open", path])
        else:
            subprocess.run(["xdg-open", path])

    def init_root(self):
        self.root = tk.Tk()
        self.root.title(__package__)
        self.root.geometry(f"{self.size[0]}x{self.size[1]}")
        roottext = "\n".join(
            [
                f"Hazelnut Gameboy (Color) Emulator Version {__version__}",
                f"Runtime: {self.runtime}",
                f"Emulator: {'GameBoy Color (CGB)' if self.gbc else 'GameBoy (DMG)'}",
            ]
        )
        self.rootlabel = ttk.Label(self.root, text=roottext)
        self.rootlabel.pack(pady=10)

    def init_select_rom_btn(self):
        self.selrom_btn = ttk.Button(
            self.root, text="select a ROM to play", command=self.spawn_session
        )
        self.selrom_btn.pack(pady=20)

    def init_instructions(self):
        self.instructions_cavity = ttk.LabelFrame(self.root, text="Instructions")
        self.instructions_cavity.pack(pady=20, padx=10)
        instructions = (
            "Controls:\n"
            "Arrow Keys: Dpad\n"
            "Z: A Button\n"
            "X: B Button\n"
            "Enter: Start\n"
            "Shift: Select\n"
            "P : Pause emulation\n"
            "R : Reset emulation\n"
        )
        self.instructions_label = ttk.Label(
            self.instructions_cavity, text=instructions, justify=tk.LEFT
        )
        self.instructions_label.pack(pady=10)

    def init_options(self):
        self.options_cavity = ttk.LabelFrame(
            self.root, text="Emulation Options", width=200, height=400
        )
        self.options_cavity.pack_propagate(False)
        self.options_cavity.pack(pady=20, padx=10, side=tk.LEFT)

        self.cgb_checkbox = tk.Checkbutton(
            self.options_cavity, text="GameBoy Color", command=self.toggle_gbc
        )
        self.cgb_checkbox.pack(pady=10)

        self.svar = tk.BooleanVar(value=True)
        self.snd_checkbox = self.cgb_checkbox = tk.Checkbutton(
            self.options_cavity,
            text="Sound emulation",
            command=self.toggle_sound,
            variable=self.svar,
        )
        self.cgb_checkbox.pack(pady=4)

        self.gbscaler = ttk.Scale(
            self.options_cavity,
            from_=1,
            to=4,
            orient=tk.HORIZONTAL,
            command=self.set_gbscale,
        )
        self.gbscaler.pack(pady=15)
        self.gbscaler_label = ttk.Label(
            self.options_cavity, text=f"GB Scale: {self.gbscale}"
        )
        self.gbscaler_label.pack(pady=5)

        self.init_palette_btns()

    def init_palette_btns(self):
        for i in range(4):
            btn = tk.Button(
                self.options_cavity,
                text=f"Set DMG Palette {i+1} {self.dmg_palette[i]}",
                command=lambda i=i: self.set_dmgcolor(i),
                bg=self.dmg_palette[i],
            )
            btn.pack(pady=5)
            setattr(self, f"dmgpal{i+1}_btn", btn)
        self.resetpal_btn = ttk.Button(
            self.options_cavity,
            text="Reset DMG Palette",
            command=self.reset_dmg_palette,
        )
        self.resetpal_btn.pack(pady=10)

    def set_dmgcolor(self, palindex):
        color = colorchooser.askcolor(title="Choose DMG Color")
        if color[1]:
            self.dmg_palette[palindex] = color[1]
            pal_btn = getattr(self, f"dmgpal{palindex+1}_btn")
            pal_btn.config(text=f"Set DMG Palette {palindex}: {color[1]}", bg=color[1])

    def reset_dmg_palette(self):
        self.dmg_palette = list(GB_LCD_PALETTE)
        for i in range(4):
            pal_btn = getattr(self, f"dmgpal{i+1}_btn")
            pal_btn.config(bg=self.dmg_palette[i])

    def set_gbscale(self, value):
        self.gbscale = int(float(value))
        self.gbscaler_label.config(text=f"GB Scale: {self.gbscale}")

    def toggle_gbc(self):
        self.gbc = not self.gbc
        roottext = "\n".join(
            [
                f"Hazelnut Gameboy (Color) Emulator Version {__version__}",
                f"Runtime: {self.runtime}",
                f"Emulator: {'GameBoy Color (CGB)' if self.gbc else 'GameBoy (DMG)'}",
            ]
        )
        self.rootlabel.config(text=roottext)
        if self.gbc:
            for i in range(4):
                pal_btn = getattr(self, f"dmgpal{i+1}_btn")
                pal_btn.pack_forget()
            self.resetpal_btn.pack_forget()

        else:
            for i in range(4):
                pal_btn = getattr(self, f"dmgpal{i+1}_btn")
                pal_btn.pack(pady=5)
            self.resetpal_btn.pack(pady=10)

    def toggle_sound(self):
        self.snd_enabled = not self.snd_enabled

    def init_utilities(self):
        self.utilities_cavity = ttk.LabelFrame(self.root, text="Utilities")
        self.utilities_cavity.pack(pady=20, padx=10, side=tk.RIGHT)
        self.showsaves_btn = ttk.Button(
            self.utilities_cavity, text="Show Saves", command=self.show_saves
        )
        self.showsaves_btn.pack(pady=10)
        self.backup_btn = ttk.Button(
            self.utilities_cavity, text="Backup Saves", command=self.backup_saves
        )
        self.backup_btn.pack(pady=10)

        self.browserom_btn = ttk.Button(
            self.utilities_cavity, text="Find ROMS", command=self.browse_roms
        )

    def start_linkcli(self):
        if self.curent_session is None:
            return
        link = GameBoyLink(self.curent_session.gameboy)
        link.init_link()

    def start_linkserv(self):
        if self.curent_session is None:
            return
        link = GameBoyLink(self.curent_session.gameboy, master=True)
        link.init_link()

    def browse_roms(self):
        webbrowser.open(WEB_ROM)

    def show_saves(self):
        self.show_folder(SessionController.save_path)

    def backup_saves(self):
        backup_name = "hazelnut-saves-backup"
        dir_ = filedialog.askdirectory()
        if not dir_:
            return
        if not os.path.exists(dir_):
            logger.error(f"No such directory {dir_}")
            return
        backup_path = os.path.join(dir_, backup_name)
        shutil.copytree(SessionController.save_path, backup_path)

    @staticmethod
    def start_session(session, scale, gbc_flag, dmgpal, snd_en):
        session = SessionController(scale, gbc_flag, dmg_palette=dmgpal, sound=snd_en)
        session.start()

    def spawn_session(self):
        rgbpal = [s2rgb(color) for color in self.dmg_palette]
        proc = mp.Process(
            target=hazelGUI.start_session,
            args=(
                self.curent_session,
                self.gbscale,
                self.gbc,
                rgbpal,
                self.snd_enabled,
            ),
        )
        proc.start()

    def start(self):
        self.root.mainloop()
