"""Runtime selection for the DinD target.

This is the ONLY runtime-divergent code in the harness. Everything else (the image, the
deploy flow, the assertions) is identical whether we run under sysbox or privileged.

  * privileged (``--privileged`` + tmpfs): what CI uses (DIND_RUNTIME=privileged), and the
    auto-detected choice when sysbox is not installed.
  * sysbox (``--runtime=sysbox-runc``): unprivileged, picked by auto-detection when installed,
    but it cannot run this platform (a user-namespaced dockerd cannot program IPVS for swarm
    service VIPs, see docs/testing.md).

Override the auto-detection with ``DIND_RUNTIME=sysbox|privileged|auto``.
"""

import os
import subprocess

SMOKE_IMAGE = "alpine:3"


def _docker(*args):
    print(f"\n[harness] docker {' '.join(args)}", end="", flush=True)
    return subprocess.run(["docker", *args], capture_output=True, text=True)


def _sysbox_available():
    """sysbox is usable iff the daemon lists the runtime AND a smoke run succeeds."""
    info = _docker("info", "--format", "{{json .Runtimes}}")
    if info.returncode != 0 or "sysbox-runc" not in (info.stdout or ""):
        return False
    smoke = _docker("run", "--rm", "--runtime=sysbox-runc", SMOKE_IMAGE, "true")
    return smoke.returncode == 0


def select_runtime():
    """Return 'sysbox' or 'privileged', honouring the DIND_RUNTIME override."""
    choice = os.environ.get("DIND_RUNTIME", "auto").strip().lower()
    if choice in ("sysbox", "privileged"):
        return choice
    if choice not in ("", "auto"):
        raise ValueError(f"DIND_RUNTIME must be sysbox|privileged|auto, got {choice!r}")
    return "sysbox" if _sysbox_available() else "privileged"


def run_flags(runtime, name, ssh_port):
    """`docker run` flags for the target. The image is identical for both runtimes."""
    common = [
        "-d",
        "--name", name,
        # Fixed hostname so the inner swarm node is always called "platformtest"; install-
        # platform.sh labels `cat /etc/hostname` as the primary node.
        "--hostname", "platformtest",
        "-p", f"{ssh_port}:22",
    ]
    if os.environ.get("DIND_PUBLISH_WEB") == "1":
        # opt-in: reach the deployed platform from the host, e.g. https://prefect.docker.localhost
        common += ["-p", "80:80", "-p", "443:443"]
    if runtime == "sysbox":
        return common + ["--runtime=sysbox-runc"]
    # privileged. Notes, each learned the hard way on a WSL2 (cgroup v1) host:
    #   * Use the DEFAULT (private) cgroup namespace, NOT --cgroupns=host, and do NOT bind
    #     /sys/fs/cgroup. With --cgroupns=host the inner swarm cannot apply CPU CFS quotas
    #     ("NanoCPUs can not be set ... cgroup is not mounted") and every service is Rejected,
    #     because the compose file sets cpus/memory limits. Private cgroupns lets Docker set
    #     up a writable cgroup tree the inner daemon can delegate from.
    #   * /tmp MUST be exec: deploy.sh runs `sudo /tmp/.../work.sh` and the install scripts
    #     exec db_backup.sh from $WORK_DIR (/tmp/...); Docker's --tmpfs defaults to noexec.
    #   * Anonymous volume at /var/lib/docker gives the inner daemon ext4-backed storage so
    #     overlay2 works - without it, overlay-on-overlay fails to extract some image layers
    #     ("failed to convert whiteout file ... operation not permitted"). Teardown drops it
    #     with `rm -f -v`. sysbox virtualizes all of this itself, so these are privileged-only.
    return common + [
        "--privileged",
        "--tmpfs", "/run",
        "--tmpfs", "/run/lock",
        "--tmpfs", "/tmp:exec",
        "-v", "/var/lib/docker",
    ]
