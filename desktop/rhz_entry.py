# SPDX-License-Identifier: Apache-2.0
"""PyInstaller entry point: `rhz.exe` is the backend server, the CLI and the MCP server at once."""

import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()
    # Diagnostics: RHIZOME_HANG_DUMP=<seconds> prints every thread's stack to stderr if the process
    # is still running after that long (used by CI to locate hangs; off by default).
    import os

    _hang = os.environ.get("RHIZOME_HANG_DUMP")
    if _hang and _hang.isdigit() and sys.stderr is not None:
        import faulthandler

        faulthandler.dump_traceback_later(int(_hang), repeat=False, file=sys.stderr, exit=False)
    from rhizome.cli import run

    run()
