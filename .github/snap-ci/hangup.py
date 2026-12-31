"""Run a command in a terminal that goes away once it has said TEXT, as with a connection that drops:
everything it started gets a HUP and, as from systemd at the end of a session, a TERM, again and again.

    hangup.py TEXT COMMAND...     exits as the command does
"""

import os
import pty
import signal
import sys
import time

text, command = sys.argv[1].encode(), sys.argv[2:]
pid, terminal = pty.fork()
if pid == 0:
    os.execvp(command[0], command)
said = b""
try:
    while text not in said and (block := os.read(terminal, 1024)):
        said += block
except OSError:  # it ended before
    pass
os.close(terminal)
status = None
for _ in range(8):
    try:
        os.killpg(pid, signal.SIGHUP)
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        break
    time.sleep(0.4)
    ended, status = os.waitpid(pid, os.WNOHANG)
    if ended:
        break
    status = None
code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1] if status is None else status)
sys.stdout.write(said.decode(errors="replace").replace("\r", "") + f"\n[the terminal is gone; exit code {code}]\n")
sys.exit(0 if code == 0 else 1)
