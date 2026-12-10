"""Ephemeral SSH key + host-key trust + the real deploy.sh invocation.

deploy.sh uses bare `ssh` / `rsync -e ssh` with BatchMode and no StrictHostKeyChecking
flag, so before the first connection we must establish trust in both directions WITHOUT
touching the user's real ~/.ssh and WITHOUT modifying deploy.sh:

  1. target trusts the client key  -> DindTarget.inject_authorized_key (via docker exec)
  2. client trusts the target host -> keyscan() into a per-session known_hosts, surfaced to
     ssh via a PATH shim.

Why a PATH shim and not HOME + ~/.ssh/config (as one might expect): OpenSSH locates the
per-user config and the default known_hosts from the *passwd* home directory, not $HOME, so
setting HOME does not redirect them (verified on OpenSSH 8.2p1). Instead we drop a tiny `ssh`
wrapper earlier on PATH that injects `-o UserKnownHostsFile=... -o StrictHostKeyChecking=...`.
Both deploy.sh's direct `ssh` and rsync's `-e ssh` resolve `ssh` from PATH, so both pick it
up, and the user's real ~/.ssh is never read or written.
"""

import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

# tests/deploy/helpers/ssh.py -> repo root is parents[3]
REPO_ROOT = Path(__file__).resolve().parents[3]
DEPLOY_DIR = REPO_ROOT / "deploy"


def generate_keypair(dest_dir):
    """Create a passphrase-less ed25519 keypair; return (private_path, public_text)."""
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    private = dest / "id_ed25519"
    subprocess.run(
        ["ssh-keygen", "-t", "ed25519", "-N", "", "-q", "-f", str(private), "-C", "platform-ci-deploy"],
        check=True,
        capture_output=True,
        text=True,
    )
    public = (dest / "id_ed25519.pub").read_text()
    return private, public


def keyscan(known_hosts, ssh_port, host="127.0.0.1", retries=15, delay=2):
    """Scan the target host key into known_hosts (sshd host key is stable from boot)."""
    kh = Path(known_hosts)
    kh.parent.mkdir(parents=True, exist_ok=True)
    last = ""
    print(f"\n[harness] Running ssh-keyscan of {host}:{ssh_port} ", end="", flush=True)
    for _ in range(retries):
        proc = subprocess.run(
            ["ssh-keyscan", "-p", str(ssh_port), host],
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            kh.write_text(proc.stdout)
            kh.chmod(0o600)
            return
        last = (proc.stderr or "") + (proc.stdout or "")
        print(".", end="", flush=True)
        time.sleep(delay)
    raise RuntimeError(f"ssh-keyscan of {host}:{ssh_port} produced no host key ({last})")


def make_ssh_wrapper(bin_dir, known_hosts):
    """Write a PATH-shadowing `ssh` wrapper that pins the per-session known_hosts and only
    offers the `-i` key. Returns the bin dir to prepend to PATH."""
    bin_dir = Path(bin_dir)
    bin_dir.mkdir(parents=True, exist_ok=True)
    real_ssh = shutil.which("ssh") or "/usr/bin/ssh"
    wrapper = bin_dir / "ssh"
    wrapper.write_text(
        "#!/bin/bash\n"
        f"exec {real_ssh} "
        f"-o UserKnownHostsFile={known_hosts} "
        "-o GlobalKnownHostsFile=/dev/null "
        "-o StrictHostKeyChecking=accept-new "
        "-o IdentitiesOnly=yes "
        '"$@"\n'
    )
    wrapper.chmod(0o755)
    return bin_dir


def verify_auth(keyfile, ssh_port, ssh_bin_dir, host="127.0.0.1", user="deploy",
                retries=12, delay=3):
    """Probe authenticated SSH the same way deploy.sh will (shim on PATH, pubkey, BatchMode).

    deploy.sh authenticates once with no retry the instant the harness hands it the target;
    ssh-keyscan only proves the host does a key exchange, not that pubkey *auth* is ready
    (which lags under sysbox while the container settles). Retrying here closes that gap and,
    on persistent failure, returns the verbose client output for diagnostics.
    Returns (ok: bool, last_output: str).
    """
    env = os.environ.copy()
    env["PATH"] = f"{ssh_bin_dir}{os.pathsep}{env.get('PATH', '')}"
    last = ""
    print(f"\n[harness] verifying SSH auth to {user}@{host}:{ssh_port} ", end="", flush=True)
    for _ in range(retries):
        proc = subprocess.run(
            ["ssh", "-v", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
             "-p", str(ssh_port), "-i", str(keyfile), f"{user}@{host}", "true"],
            env=env, capture_output=True, text=True,
        )
        if proc.returncode == 0:
            return True, ""
        last = (proc.stdout or "") + (proc.stderr or "")
        print(".", end="", flush=True)
        time.sleep(delay)
    return False, last


def format_proc(proc, label="deploy.sh"):
    """Readable failure report for an assertion message (tails the noisy output)."""
    return (
        f"{label} exited rc={proc.returncode}\n"
        f"--- stdout (tail) ---\n{(proc.stdout or '')[-8000:]}\n"
        f"--- stderr (tail) ---\n{(proc.stderr or '')[-4000:]}"
    )


def _tee_pipe(pipe, lines, dest):
    """Read text lines from pipe, append to lines, and echo to dest (sys.stdout/stderr)."""
    for line in iter(pipe.readline, ""):
        lines.append(line)
        dest.write(line)
        dest.flush()
    pipe.close()


def run_deploy(*, workscript, keyfile, ssh_port, ssh_bin_dir, environment="ci", args=(),
               extra_env=None, timeout=1200, host="127.0.0.1"):
    """Run the real deploy/deploy.sh exactly as an operator would (SSH -> target), with the
    work script's arguments (e.g. the app name for install-app.sh) and, when the environment
    has OVERLAY_DIR (a site repository's tests), that overlay.

    stdout and stderr are streamed live to sys.stdout/sys.stderr so they appear in the
    pytest log when --capture=tee-sys is active, and are also captured for format_proc().
    """
    env = os.environ.copy()
    env["PATH"] = f"{ssh_bin_dir}{os.pathsep}{env.get('PATH', '')}"
    env.update(
        {
            "KEYFILE": str(keyfile),
            "SERVER": f"deploy@{host}",
            "PORT": str(ssh_port),
            "ENVIRONMENT": environment,
            "USE_SUDO": "true",
        }
    )
    if extra_env:
        env.update({k: str(v) for k, v in extra_env.items()})
    print(f"\n[harness] running deploy.sh {workscript} {' '.join(args)} with environment {environment}",
          end="", flush=True)

    proc = subprocess.Popen(
        ["bash", "deploy.sh", workscript, *args],
        cwd=str(DEPLOY_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    stdout_lines: list = []
    stderr_lines: list = []
    t_out = threading.Thread(target=_tee_pipe, args=(proc.stdout, stdout_lines, sys.stdout))
    t_err = threading.Thread(target=_tee_pipe, args=(proc.stderr, stderr_lines, sys.stderr))
    t_out.start()
    t_err.start()

    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        t_out.join()
        t_err.join()
        raise

    t_out.join()
    t_err.join()

    return subprocess.CompletedProcess(
        args=proc.args,
        returncode=proc.returncode,
        stdout="".join(stdout_lines),
        stderr="".join(stderr_lines),
    )
