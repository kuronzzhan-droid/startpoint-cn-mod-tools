"""Serve the real Studio character form against isolated test data."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from pytest import MonkeyPatch

from test_studio_char_c12b import seed_native_mana
from test_studio_character_authoring import CREATE, IDENTITY, _response, formal_authoring
from wf.studio.devrun import DevRunService
from wf.studio.server import serve


def main():
    root = Path(__file__).resolve().parents[1]
    cache = root / ".pytest_cache"
    cache.mkdir(exist_ok=True)
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 62810
    with TemporaryDirectory(prefix="char-ui-", dir=cache) as temp, MonkeyPatch.context() as patch:
        case = formal_authoring.__wrapped__(Path(temp), patch)
        seed_native_mana(case)
        app = case.new_app()
        app.devrun.service = DevRunService(app, config_loader=lambda: case.cfg)
        _response(app, "POST", CREATE, {**IDENTITY, "inputs": case.data})
        with serve(app, port=port, static_root=root / "studio/dist") as server:
            print(f"http://{server.server_address[0]}:{server.server_port}", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
