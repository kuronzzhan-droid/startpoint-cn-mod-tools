"""Serve a local Stage S09 browser fixture from the built Studio UI.

Run this module from the repository root with PYTHONPATH set to the root.
The optional positional argument is the local port.
"""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from test_boss_entry_boundaries import both_state
from test_studio_stage_activity import activity, legacy_stage
from test_studio_stage_draft import app as stage_app
from test_studio_stage_encounter import base
from test_studio_stage_practice import practice_app
from wf.boss import schema
from wf.studio.server import serve


def main():
    root = Path(__file__).resolve().parents[1]
    cache = root / ".pytest_cache"
    cache.mkdir(exist_ok=True)
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 62809
    with TemporaryDirectory(prefix="stage-s09-", dir=cache) as temp:
        folder = Path(temp)
        app = stage_app.__wrapped__(folder)
        app = activity.__wrapped__(app, base.__wrapped__())
        app = practice_app.__wrapped__(app, base.__wrapped__())
        legacy_stage(app)
        both = both_state(folder)
        for logical in (schema.QUEST_TABLES["boss_battle"], schema.BOTH_MAP, schema.BOTH_GROUP):
            app.source.view.files[logical] = both.base.files[logical]
        app.source.view.index = app.source.view.files
        with serve(app, port=port, static_root=root / "studio/dist") as server:
            print(f"http://{server.server_address[0]}:{server.server_port}", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
