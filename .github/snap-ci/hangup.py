"""Run a command in a terminal that goes away once it has said TEXT, as with a connection that drops:
what it started gets a HUP, and every write to the terminal fails. (Seen with ssh -t and sudo on 24.04.)

    hangup.py TEXT COMMAND...     exits as the command does
"""

import os
import pty
import signal
import sys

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
os.killpg(pid, signal.SIGHUP)
code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
sys.stdout.write(said.decode(errors="replace").replace("\r", "") + f"\n[the terminal is gone; exit code {code}]\n")
sys.exit(0 if code == 0 else 1)
