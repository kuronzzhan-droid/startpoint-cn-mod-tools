"""Exercise the same handoff as the shared PC test launcher without Unity or accounts."""
from pathlib import Path
import sys

import unity_gate

exe, *args = sys.argv[1:]
unity_gate.wait_175()
fd, slot = unity_gate._acquire("pc_test_launch")
try:
    unity_gate.wait("pc_test_launch", player=True)
    proc = unity_gate._Orig([exe, *args], cwd=str(Path(exe).parent), **unity_gate.no_focus_kwargs())
except BaseException:
    slot.unlink(missing_ok=True)
    raise
unity_gate._hold(fd, slot, proc, "pc_test_launch")
proc.wait()
