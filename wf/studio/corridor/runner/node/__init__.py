"""V8 host for the same read-only product bytes used by QuickJS."""
from base64 import b64encode
from pathlib import Path
import subprocess

from ..protocol import SCRIPT_TIMEOUT_MS, decode, encode


def run(bundle, case, *, executable="node", timeout_ms=SCRIPT_TIMEOUT_MS, execute=subprocess.run):
    request = dict(lane=bundle.lane, expected=bundle.identity, timeout_ms=timeout_ms,
                   flag_keys=sorted(bundle.identity["flags"]), case=case,
                   source=b64encode(bundle.source_gzip).decode("ascii"),
                   vfs=b64encode(bundle.vfs_gzip).decode("ascii"))
    proc = execute(
        [executable, str(Path(__file__).with_name("host.cjs"))],
        input=encode(request), capture_output=True, timeout=timeout_ms / 1000 + 40,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=False,
    )
    if proc.returncode:
        raise RuntimeError(proc.stderr.decode("utf-8", "replace").strip()[-1500:])
    return decode(proc.stdout)
