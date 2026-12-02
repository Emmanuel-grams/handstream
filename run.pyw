"""Starts Handstream without a console window. The installed Handstream.exe is built from this file."""

import multiprocessing
import sys

if __name__ == "__main__":
    # The phone connection and the captures run in processes of their own, started from this same
    # program: in the installed app, this is where such a process takes its own path.
    multiprocessing.freeze_support()
    from handstream.__main__ import main

    sys.exit(main())
