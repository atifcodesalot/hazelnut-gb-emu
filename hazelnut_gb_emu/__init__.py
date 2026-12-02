

import pathlib
import pygame
import os

__author__ = "Burzum"
__version__ = "0.3.0"


HOME_PATH = pathlib.Path.home()
RESOURCE_PATH = os.path.join(HOME_PATH, ".hazelnut_gb_emu")


if not os.path.exists(RESOURCE_PATH):
    os.mkdir(RESOURCE_PATH)



pygame.font.init()