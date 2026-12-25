"""Run P3 validation for changed logical Unity tables and DSL inputs."""
from dataclasses import dataclass
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from .runner.inputs import InputError
from .runner.protocol import decode

WINDOWS_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9\xb9\xb2\xb3]|LPT[1-9\xb9\xb2\xb3])", re.I)
DSL_SUFFIXES = (".action.dsl.amf3.deflate", ".action.dsl.json", ".esdl.amf3.deflate", ".esdl.json")


@dataclass(frozen=True)
class UnityChanges:
    # The projector supplies the diff against the effective Unity base for this revision.
    base_sha256: str
    files: dict[str, bytes]
    wfcheck_command: tuple[str, ...]
    scratch: Path


def validate_unity(changes, process):
    if changes is None:
        return {"status": "not_projected"}
    if not changes.files:
        return {"status": "unchanged"}
    if not changes.wfcheck_command:
        raise InputError("WFCHECK_REQUIRED", "/unity")
    with TemporaryDirectory(dir=changes.scratch, prefix="corridor-wfcheck-") as directory:
        overlay = Path(directory)
        staged = set()
        for key, value in sorted(changes.files.items()):
            parts = key.split("/")
            invalid_part = any(
                not part or part.endswith((".", " ")) or WINDOWS_DEVICE.fullmatch(part.split(".")[0].rstrip())
                for part in parts
            )
            table_or_dsl = (key.startswith("master/") and key.endswith(".orderedmap")) or key.endswith(DSL_SUFFIXES)
            if invalid_part or re.search(r'[\\:<>|"*?\x00-\x1f]', key) or key.lower() in staged or not table_or_dsl:
                raise InputError("INVALID_UNITY_INPUT", "/unity/files", actual=key)
            staged.add(key.lower())
            target = overlay.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(value)
        result = process.run([*changes.wfcheck_command, "validate", "--dev-data-dir", directory],
                             timeout=300, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), tree=True)
    try:
        payload = decode(result.stdout)
    except ValueError as error:
        raise InputError("WFCHECK_INVALID_RESPONSE", "/unity") from error
    if result.returncode not in (0, 1) or not isinstance(payload, dict) or type(payload.get("ok")) is not bool:
        raise InputError("WFCHECK_FAILED", "/unity", actual=result.returncode)
    status = "passed" if result.returncode == 0 and payload["ok"] else "blocked"
    return {"status": status, "files": sorted(changes.files), "summary": payload.get("summary", {}),
            "issues": payload.get("issues", [])}
