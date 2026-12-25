"""Run the existing P3 DLL in acceptance tests without compiling anything."""
import argparse
import os
from pathlib import Path
import runpy
import subprocess
import sys

parser = argparse.ArgumentParser()
parser.add_argument("--repo", type=Path, required=True)
parser.add_argument("--unity-tree", type=Path, required=True)
parser.add_argument("--store-dir", type=Path, required=True)
config, args = parser.parse_known_args()
headless = Path(os.environ["WF_C13_HEADLESS"])
wfcheck = runpy.run_path(str(headless / "wfcheck.py"))
runner = headless / "obj/runner"
command = [str(wfcheck["DOTNET"]), "exec", "--runtimeconfig", str(runner / "WfCheck.runtimeconfig.json"),
           str(runner / "WfCheck.dll"), args[0],
           *wfcheck["base_asset_args"](config.repo, config.unity_tree, str(config.store_dir)), *args[1:]]
result = subprocess.run(command, check=False, capture_output=True,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
sys.stdout.buffer.write(result.stdout)
sys.stderr.buffer.write(result.stderr)
raise SystemExit(result.returncode)
