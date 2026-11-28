
from .emu_core.cartridge import *
from .emu_core import logger
from pypy_setup import *
from .emu_core import __version__
from .hazelGUI import hazelGUI

import sys

RUNTIME = sys.implementation.name



def main():
    if RUNTIME != "pypy":
        try:
            try_pypy(*sys.argv[1:])
        except subprocess.CalledProcessError:
            logger.info("Shutting down.")
            sys.exit("Bye bye!")
    gui = hazelGUI(RUNTIME, (400, 500))
    gui.start()


if __name__ == "__main__":
    main()
