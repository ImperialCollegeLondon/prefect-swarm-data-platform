"""Session fixtures for the DinD deploy-script test harness.

One throwaway AlmaLinux+systemd+docker target is built and booted per pytest session; the
deploy tests (the platform, then the example app) run the real deploy/deploy.sh against it
over SSH, then it is torn down leaving no host traces.

conftest.py re-exports these fixtures. A site repository runs these same tests against its own
overlay (OVERLAY_DIR, see docs/testing.md) and adds its own tests, whose conftest.py re-exports
them too (`from harness import *`). Each conftest then has its own copy of every fixture, so
the expensive ones keep their result in _SESSION and the whole pytest session shares ONE target.
"""

import os
import re
import socket
import subprocess
import sys
from collections.abc import Generator
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import ssh
from helpers.config import env_roots, load_ci_config
from helpers.dind import DindTarget, register_secret
from helpers.registry import ensure_running as _ensure_registry
from helpers.registry import prime_registry as _prime_registry
from helpers.runtime import select_runtime

REPO_ROOT = Path(__file__).resolve().parents[2]
TARGET_DIR = Path(__file__).resolve().parent / "target"
IMAGE_TAG = os.environ.get("TEST_TARGET_IMAGE", "platform-deploy-ci-target:latest")
CONTAINER_PREFIX = os.environ.get("TEST_TARGET_PREFIX", "platform-target-")
# Where the target's published ports are reachable. 127.0.0.1 when docker runs on this machine;
# from a devcontainer using the host's docker (docker-outside-of-docker) published ports are on
# the docker host instead, e.g. DIND_HOST=172.17.0.1 (the default bridge gateway).
DIND_HOST = os.environ.get("DIND_HOST", "127.0.0.1")
# settings whose values are secrets
SECRET_NAME = re.compile(r"PASSWORD|SECRET|_KEY$|TOKEN|_PAT$")
# results of the session fixtures, shared by every conftest that re-exports them
_SESSION: dict = {}


def _once(name, factory):
    if name not in _SESSION:
        _SESSION[name] = factory()
    return _SESSION[name]


# --------------------------------------------------------------------------- helpers
def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _remove_leftover_targets():
    """Safety net: kill any <prefix>* target container left by a crashed previous run."""
    proc = subprocess.run(
        ["docker", "ps", "-aq", "--filter", f"name={CONTAINER_PREFIX}"],
        capture_output=True, text=True,
    )
    for cid in (proc.stdout or "").split():
        print(f"\n[harness] removing leftover container {cid}", end="", flush=True)
        subprocess.run(["docker", "rm", "-f", "-v", cid], capture_output=True, text=True)


def _ci_env_dirs():
    return [root / "deploy" / "envs" / "ci" for root in env_roots()]


def _snapshot_ci_envs():
    """Every file in the deploy/envs/ci folders: path -> (bytes, mode)."""
    snap = {}
    for d in _ci_env_dirs():
        for path in d.rglob("*"):
            if path.is_file():
                snap[path] = (path.read_bytes(), path.stat().st_mode & 0o777)
    return snap


def _restore_ci_envs(snap):
    for d in _ci_env_dirs():
        for path in d.rglob("*"):
            if path.is_file() and path not in snap:
                path.unlink()
    for path, (data, mode) in snap.items():
        path.write_bytes(data)
        path.chmod(mode)


# --------------------------------------------------------------------------- fixtures
@pytest.fixture(scope="session")
def registry_cache() -> int:
    """Ensure the local plain registry is running. Returns its host port.

    The registry:2 container (helpers/registry.py) persists across test sessions so
    pushed images are served from local disk on subsequent runs without contacting
    Docker Hub.
    """
    return _once("registry_cache", _ensure_registry)


@pytest.fixture(scope="session")
def primed_registry(registry_cache, ci_config) -> int:
    """Push all Docker Hub images the DinD target needs into the local registry.

    Images are pushed once from the host cache; repeat runs skip layers that are
    already present. Returns the registry port so callers can build the mirror URL.
    """
    _pg = ci_config["postgres_image"]
    _pg_ver = ci_config["raw"]["POSTGRES_VERSION"]
    _prefect = ci_config["prefect_image"]
    _python = f"python:{ci_config['raw']['APIKEY_AUTH_PYTHON_TAG']}"
    # quay.io images (keycloak, oauth2-proxy) can't go through the Docker Hub mirror; the
    # target pulls those itself.
    _once("primed_registry", lambda: _prime_registry([
        "docker:cli",
        "hello-world:latest",
        "alpine:3.19",
        "alpine:3.20",
        "traefik:v3.7",
        "traefik/whoami:v1.11.0",
        _python,
        _pg,
        f"prodrigestivill/postgres-backup-local:{_pg_ver}-alpine",
        "dpage/pgadmin4:latest",
        "redis:7",
        _prefect,
        "shizunge/gantry",
        "crazymax/swarm-cronjob:latest",
        f"{ci_config['raw']['HELIOPUDDLE_IMAGE']}:{ci_config['raw']['HELIOPUDDLE_IMAGE_TAG']}",
    ]) or True)
    return registry_cache


@pytest.fixture(scope="session")
def ci_config():
    config = _once("ci_config", load_ci_config)
    # never print a configured secret (the harness echoes every command it runs)
    for name, value in config["raw"].items():
        if SECRET_NAME.search(name):
            register_secret(value)
    return config


@pytest.fixture(scope="session")
def runtime():
    rt = _once("runtime", select_runtime)
    print(f"\n[harness] DinD runtime: {rt}", end="", flush=True)
    return rt


@pytest.fixture(scope="session")
def target_image(runtime, ci_config):
    """Build the AlmaLinux target image once per session. Its sudoers entry names the remote
    work script of this PROJECT_NAME (/tmp/deploy-<PROJECT_NAME>/work.sh), as on a real server."""
    def build():
        print(f"\n[harness] building target image {IMAGE_TAG}", end="", flush=True)
        subprocess.run(
            ["docker", "build", "-t", IMAGE_TAG,
             "--build-arg", f"WORK_SCRIPT=/tmp/deploy-{ci_config['project']}/work.sh",
             str(TARGET_DIR)],
            check=True,
        )
        return IMAGE_TAG
    return _once("target_image", build)


class DeployHarness:
    """Bundle of everything a test needs to run a deploy against the live target."""

    def __init__(self, target, keyfile, ssh_bin_dir, ssh_port, config):
        self.target = target
        self.keyfile = keyfile
        self.ssh_bin_dir = ssh_bin_dir
        self.ssh_port = ssh_port
        self.config = config

    def deploy(self, workscript, *args, extra_env=None, timeout=1200):
        return ssh.run_deploy(
            host=DIND_HOST,
            workscript=workscript,
            args=args,
            keyfile=self.keyfile,
            ssh_port=self.ssh_port,
            ssh_bin_dir=self.ssh_bin_dir,
            environment="ci",
            extra_env=extra_env,
            timeout=timeout,
        )


@pytest.fixture(scope="session")
def target(target_image, ci_config, runtime, primed_registry, tmp_path_factory) -> Generator[DeployHarness, None, None]:
    """Boot the target, establish two-way SSH trust, init the inner swarm, yield a handle."""
    if "target" in _SESSION:
        # another conftest's copy of this fixture booted it, and tears it down
        yield _SESSION["target"]
        return
    _remove_leftover_targets()

    workdir = tmp_path_factory.mktemp("platformci")
    known_hosts = workdir / "known_hosts"

    # Restore the ci settings to their committed state on teardown no matter what secrets a
    # test wrote (and remove any file a test created).
    ci_env_snapshot = _snapshot_ci_envs()

    keyfile, public_key = ssh.generate_keypair(workdir / "keys")
    ssh_port = _free_port()
    name = f"{CONTAINER_PREFIX}{os.getpid()}"

    handle = DindTarget(name=name, ssh_port=ssh_port, runtime=runtime)
    try:
        print(f"\n[harness] starting target {name} (ssh {DIND_HOST}:{ssh_port})", end="", flush=True)
        handle.create(target_image)
        handle.wait_systemd(timeout=180)
        handle.wait_docker(timeout=180)

        # 1. Point the inner Docker daemon at the local registry so that all Docker Hub
        #    image pulls are served from local disk. Images are pre-pushed into the
        #    registry by the primed_registry fixture, so no Docker Hub contact happens
        #    at runtime. Distribution manifests are correctly stored so Docker Swarm
        #    can pin services by digest.
        gateway = handle.gateway_ip()
        mirror_url = f"http://{gateway}:{primed_registry}"
        print(f"\n[harness] configuring registry mirror {mirror_url}", end="", flush=True)
        handle.configure_registry_mirror(mirror_url)

        # 2. target trusts client key (auth), via docker exec - no SSH yet.
        handle.inject_authorized_key(public_key)
        # 3. init inner swarm so install-platform.sh can label the node primary.
        handle.swarm_init()
        # 4. client trusts target host key (host-key verification), without touching ~/.ssh:
        #    keyscan into a per-session known_hosts surfaced via a PATH `ssh` shim.
        ssh.keyscan(known_hosts, ssh_port, host=DIND_HOST)
        ssh_bin_dir = ssh.make_ssh_wrapper(workdir / "bin", known_hosts)

        # 5. Confirm pubkey auth actually works before handing the target to deploy.sh
        #    (which authenticates once, with no retry). Fails fast with the real reason.
        ok, why = ssh.verify_auth(keyfile, ssh_port, ssh_bin_dir, host=DIND_HOST)
        if not ok:
            raise RuntimeError(
                "authenticated SSH to the target failed during bootstrap - this is what "
                f"deploy.sh hits.\n=== ssh -v (client) ===\n{why}\n"
                f"=== target sshd diagnostics ===\n{handle.ssh_auth_diagnostics()}"
            )

        print(f"\n[harness] target {name} ready for deploy", end="", flush=True)

        _SESSION["target"] = DeployHarness(handle, keyfile, ssh_bin_dir, ssh_port, ci_config)
        yield _SESSION["target"]
    finally:
        _SESSION.pop("target", None)
        if os.environ.get("KEEP_TARGET") == "1":
            # opt-in: leave the deployed target running for manual checks. The next session
            # removes it (_remove_leftover_targets), or: docker rm -f -v <name>
            print(f"\n[harness] KEEP_TARGET=1, leaving {name} running", flush=True)
        else:
            handle.remove()
            _remove_leftover_targets()
        _restore_ci_envs(ci_env_snapshot)
