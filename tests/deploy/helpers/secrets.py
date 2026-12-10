"""Write runtime secrets / overrides into the ci environment's settings files.

Reuses the production deploy/set_env_var.py exactly as the deploy workflows do. The conftest
`target` fixture snapshots every deploy/envs/ci folder (this repository's and the overlay's)
before any test runs and restores it on teardown, so anything written here is dropped after the
session (no secrets left behind).
"""

import os
import subprocess
import sys

from helpers.config import REPO_ROOT, env_file


def set_ci_env(key, value, scope="platform", app=None):
    """Set KEY=value in the ci settings file of a scope: platform.env, shared.env or, for an
    app, apps/<app>.env (the overlay's file when it has one). Empty values are skipped."""
    relative = f"apps/{app}.env" if scope == "app" else f"{scope}.env"
    path = env_file(relative)
    subprocess.run(
        # the value through the environment, as the workflows pass it, never the command line
        [sys.executable, str(REPO_ROOT / "deploy" / "set_env_var.py"), str(path), key],
        env={**os.environ, key: value or ""},
        check=True,
        capture_output=True,
        text=True,
    )
