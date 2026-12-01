"""macOS owner-death monitor. Executed with isolated Python before starting Seatbelt."""

import os
import signal
import subprocess
import sys
import threading
from contextlib import suppress


def supervise(owner_fd, command):
    # The sandboxed tree never inherits the lifetime pipe or its write end.
    child = subprocess.Popen(command, start_new_session=True, close_fds=True)

    def stop_tree():
        with suppress(ProcessLookupError):
            os.killpg(child.pid, signal.SIGKILL)

    def watch_owner():
        try:
            os.read(owner_fd, 1)
        finally:
            stop_tree()

    threading.Thread(target=watch_owner, daemon=True).start()
    try:
        return child.wait()
    finally:
        stop_tree()


if __name__ == "__main__":
    code = supervise(int(sys.argv[1]), sys.argv[2:])
    if code < 0:
        sig = -code
        if sig not in (signal.SIGKILL, signal.SIGSTOP):
            signal.signal(sig, signal.SIG_DFL)
        os.kill(os.getpid(), sig)
    sys.exit(code)
