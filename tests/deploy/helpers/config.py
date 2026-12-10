"""The deploy settings of the ci environment, host-side, exactly as a deploy loads them.

deploy.sh builds the bundle (this repository's platform files, with OVERLAY_DIR's on top when
a site repository runs these tests against its overlay) and lib/env.sh loads it: the same is
done here (deploy.sh BUNDLE_ONLY=..., then load_env in bash), so the assertions use the real
merged, expanded values instead of hard-coded ones.

OVERLAY_DIR (environment): a site repository's root, the same OVERLAY_DIR its deploys use.
"""

import json
import os
import subprocess
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
OVERLAY_DIR = Path(os.environ["OVERLAY_DIR"]).resolve() if os.environ.get("OVERLAY_DIR") else None
ENVIRONMENT = "ci"


def env_roots():
    """The roots whose deploy/envs/ci the deploy bundles: this repository, then the overlay."""
    return [REPO_ROOT] + ([OVERLAY_DIR] if OVERLAY_DIR else [])


def env_file(relative):
    """The settings file deploy/envs/ci/<relative> a deploy uses: the overlay's when it has one
    (the bundle takes whole files from the overlay), else this repository's."""
    for root in reversed(env_roots()):
        path = root / "deploy" / "envs" / ENVIRONMENT / relative
        if path.exists():
            return path
    return REPO_ROOT / "deploy" / "envs" / ENVIRONMENT / relative


def build_bundle(dest, workscript="install-platform.sh"):
    env = dict(os.environ, ENVIRONMENT=ENVIRONMENT, BUNDLE_ONLY=str(dest))
    if OVERLAY_DIR:
        env["OVERLAY_DIR"] = str(OVERLAY_DIR)
    subprocess.run(
        ["bash", str(REPO_ROOT / "deploy" / "deploy.sh"), workscript],
        env=env, check=True, capture_output=True, text=True,
    )


def load_scope(scope="platform", app=None):
    """Every variable of a settings scope (platform, app or shared), as a deploy loads it."""
    with tempfile.TemporaryDirectory() as tmp:
        bundle = Path(tmp) / "bundle"
        build_bundle(bundle)
        script = (
            'source "$1/lib/env.sh" && load_env "$1" "$2" "$3" "$4" >/dev/null && '
            'python3 -c "import json, os; print(json.dumps(dict(os.environ)))"'
        )
        proc = subprocess.run(
            ["bash", "-c", script, "_", str(bundle), ENVIRONMENT, scope, app or ""],
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": tmp},
            check=True, capture_output=True, text=True,
        )
    return json.loads(proc.stdout)


def load_ci_config():
    """The ci platform settings, plus the derived values the assertions use."""
    merged = load_scope("platform")
    return {
        "network": merged["DOCKER_NETWORK"],
        "project": merged["PROJECT_NAME"],
        "postgres_user": merged["POSTGRES_USER"],
        "postgres_password": merged["POSTGRES_PASSWORD"],
        "postgres_image": f"postgres:{merged['POSTGRES_VERSION']}-alpine",
        "prefect_image": f"prefecthq/prefect:{merged['PREFECT_IMAGE_TAG']}",
        "prefect_port": int(merged["PREFECT_PORT"]),
        "raw": merged,
    }
