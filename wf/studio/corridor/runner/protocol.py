"""JSON wire helpers shared by the two offline hosts."""
import json
from pathlib import Path

DRIVER = Path(__file__).with_name("dispatch.js")
SCRIPT_TIMEOUT_MS = 300_000


def encode(value):
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def decode(raw):
    def invalid_constant(value):
        raise ValueError(f"Invalid JSON number {value}")

    return json.loads(raw, parse_constant=invalid_constant)
