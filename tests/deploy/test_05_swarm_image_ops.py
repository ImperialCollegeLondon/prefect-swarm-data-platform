"""test_05: unit tests for swarm_pull_images and swarm_cleanup_old_images in deploy-utils.sh.

These tests exercise the shared bash functions directly against the live DinD target using
only small public images (hello-world, alpine). No registry credentials are needed.

The swarm must be initialised (the `target` fixture handles this), but the platform stack
from test_01 does not need to be running — only a single-node swarm is needed.
"""

from pathlib import Path

import pytest

pytestmark = pytest.mark.order(5)

REPO_ROOT = Path(__file__).resolve().parents[2]
DEPLOY_UTILS_SH = REPO_ROOT / "deploy" / "scripts" / "deploy-utils.sh"
REMOTE_UTILS = "/tmp/test_deploy_utils.sh"


# --------------------------------------------------------------------------- helpers


def _prefix(target):
    return target.config["raw"]["SWARM_JOB_PREFIX"]


def _run_utils_fn(target, fn_call, timeout=600):
    """Source deploy-utils.sh on the DinD target and invoke a bash function, with the
    environment's SWARM_JOB_PREFIX as the install scripts have it."""
    return target.target.exec(
        "bash", "-c",
        f"export SWARM_JOB_PREFIX={_prefix(target)} && source {REMOTE_UTILS} && {fn_call}",
        check=False,
        timeout=timeout,
    )


def _no_stray_services(t, prefix):
    """Assert no swarm services named with PREFIX remain after the function returns."""
    svcs = t.exec(
        "docker", "service", "ls",
        "--filter", f"name={prefix}",
        "--format", "{{.Name}}",
        check=False,
    )
    names = (svcs.stdout or "").strip()
    assert names == "", f"stray service(s) left behind with prefix '{prefix}':\n{names}"


# --------------------------------------------------------------------------- fixtures


@pytest.fixture(autouse=True)
def upload_utils(target):
    """Copy deploy-utils.sh onto the DinD target before each test; remove it after."""
    t = target.target
    t.exec(
        "bash", "-c", f"cat > {REMOTE_UTILS} && chmod +x {REMOTE_UTILS}",
        stdin=DEPLOY_UTILS_SH.read_text(),
    )
    yield
    t.exec("bash", "-c", f"rm -f {REMOTE_UTILS}", check=False)


# --------------------------------------------------------------------------- tests


@pytest.mark.timeout(600)
def test_swarm_pull_images(target):
    """swarm_pull_images deploys a temporary global service that pulls the image on every node."""
    t = target.target

    # Ensure the test image is absent so the pull is observable.
    t.exec("docker", "rmi", "-f", "hello-world:latest", check=False)

    result = _run_utils_fn(target, "swarm_pull_images hello-world:latest")
    assert result.returncode == 0, (
        "swarm_pull_images failed\n"
        f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"
    )

    # Image must now be present on this (single-node) swarm.
    inspect = t.exec("docker", "image", "inspect", "hello-world:latest", check=False)
    assert inspect.returncode == 0, "hello-world:latest not present after swarm_pull_images"

    # The temporary service must have been removed.
    _no_stray_services(t, f"{_prefix(target)}-swarm-pull")

    # Cleanup.
    t.exec("docker", "rmi", "-f", "hello-world:latest", check=False)


@pytest.mark.timeout(600)
def test_swarm_cleanup_old_images_keeps_current(target):
    """swarm_cleanup_old_images removes old tags of an image and preserves the current tag."""
    t = target.target

    # Pull two distinct versions of the same image.
    t.exec("docker", "pull", "alpine:3.19", check=True, timeout=120)
    t.exec("docker", "pull", "alpine:3.20", check=True, timeout=120)

    # Both must be present before cleanup.
    assert t.exec("docker", "image", "inspect", "alpine:3.19", check=False).returncode == 0
    assert t.exec("docker", "image", "inspect", "alpine:3.20", check=False).returncode == 0

    result = _run_utils_fn(target, "swarm_cleanup_old_images alpine:3.20")
    assert result.returncode == 0, (
        "swarm_cleanup_old_images failed\n"
        f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"
    )

    # Old tag must be gone.
    old = t.exec("docker", "image", "inspect", "alpine:3.19", check=False)
    assert old.returncode != 0, "alpine:3.19 was not removed by swarm_cleanup_old_images"

    # Current (keep) tag must survive.
    new = t.exec("docker", "image", "inspect", "alpine:3.20", check=False)
    assert new.returncode == 0, "alpine:3.20 was incorrectly removed by swarm_cleanup_old_images"

    _no_stray_services(t, f"{_prefix(target)}-swarm-cleanup")

    t.exec("docker", "rmi", "-f", "alpine:3.20", check=False)


@pytest.mark.timeout(600)
def test_swarm_cleanup_removes_all_when_no_tag(target):
    """swarm_cleanup_old_images with no keep-tag (IMAGE:) removes all versions of the image."""
    t = target.target

    t.exec("docker", "pull", "alpine:3.19", check=True, timeout=120)
    assert t.exec("docker", "image", "inspect", "alpine:3.19", check=False).returncode == 0

    # Trailing colon with no tag signals "remove all versions".
    result = _run_utils_fn(target, "swarm_cleanup_old_images alpine:")
    assert result.returncode == 0, (
        "swarm_cleanup_old_images (remove-all) failed\n"
        f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"
    )

    gone = t.exec("docker", "image", "inspect", "alpine:3.19", check=False)
    assert gone.returncode != 0, "alpine:3.19 still present after remove-all cleanup"

    _no_stray_services(t, f"{_prefix(target)}-swarm-cleanup")


@pytest.mark.timeout(600)
def test_swarm_cleanup_old_images_keeps_every_named_tag(target):
    """Two tags of the same repo (e.g. an app image and its variant) are both kept."""
    t = target.target
    for tag in ("3.19", "3.20"):
        t.exec("docker", "pull", f"alpine:{tag}", timeout=300)

    result = _run_utils_fn(target, "swarm_cleanup_old_images alpine:3.19 alpine:3.20")
    assert result.returncode == 0, (
        "swarm_cleanup_old_images failed\n"
        f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"
    )
    for tag in ("3.19", "3.20"):
        kept = t.exec("docker", "image", "inspect", f"alpine:{tag}", check=False)
        assert kept.returncode == 0, f"alpine:{tag} was removed although it was named to keep"
    _no_stray_services(t, f"{_prefix(target)}-swarm-cleanup")


@pytest.mark.timeout(600)
def test_swarm_pull_waits_for_the_configured_time(target):
    """The pull waits 30 minutes by default (large images), or SWARM_PULL_TIMEOUT seconds."""
    t = target.target
    for env, expected in (("", "timeout 1800s"), ("SWARM_PULL_TIMEOUT=900 ", "timeout 900s")):
        result = _run_utils_fn(target, f"{env}swarm_pull_images hello-world:latest")
        assert result.returncode == 0, f"swarm_pull_images failed\n{result.stdout}\n{result.stderr}"
        assert expected in result.stdout, f"expected '{expected}' in:\n{result.stdout}"
    t.exec("docker", "rmi", "-f", "hello-world:latest", check=False)
    _no_stray_services(t, f"{_prefix(target)}-swarm-pull")


@pytest.mark.timeout(600)
def test_swarm_verify_images_passes_when_every_image_is_present(target):
    """swarm_verify_images reports each image on each node and leaves no service behind."""
    t = target.target
    for tag in ("3.19", "3.20"):
        t.exec("docker", "pull", f"alpine:{tag}", timeout=300)

    result = _run_utils_fn(target, "swarm_verify_images alpine:3.19 alpine:3.20")
    assert result.returncode == 0, (
        f"swarm_verify_images failed\n--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"
    )
    for tag in ("3.19", "3.20"):
        assert "OK" in result.stdout and f"alpine:{tag}" in result.stdout
    assert "MISSING" not in result.stdout
    _no_stray_services(t, f"{_prefix(target)}-swarm-verify")

    t.exec("docker", "rmi", "-f", "alpine:3.19", "alpine:3.20", check=False)


@pytest.mark.timeout(600)
def test_swarm_verify_images_fails_naming_the_missing_image(target):
    """A missing image fails the verification, and the output names the node and the image."""
    t = target.target
    t.exec("docker", "pull", "alpine:3.20", timeout=300)
    t.exec("docker", "rmi", "-f", "alpine:3.19", check=False)

    result = _run_utils_fn(target, "swarm_verify_images alpine:3.20 alpine:3.19")
    assert result.returncode != 0, f"swarm_verify_images passed with a missing image\n{result.stdout}"
    assert "MISSING" in result.stdout and "alpine:3.19" in result.stdout, result.stdout
    # the image that is there is still reported, so the output says exactly what is missing
    assert "alpine:3.20" in result.stdout
    _no_stray_services(t, f"{_prefix(target)}-swarm-verify")

    t.exec("docker", "rmi", "-f", "alpine:3.20", check=False)
