"""Lifecycle and readiness for the Docker-in-Docker target container.

DindTarget wraps `docker run/exec/rm` against a single AlmaLinux+systemd+docker container.
Everything the harness does to the *inside* of the target goes through `docker exec`, which
talks to the daemon directly and needs no SSH - that is how we break the chicken-and-egg of
"can't SSH in to set up SSH".
"""

import json
import shlex
import subprocess
import time
import uuid

from . import runtime as runtime_mod


class DindError(RuntimeError):
    pass


# Secrets the harness knows (passwords, client secrets, tokens): masked wherever it prints a
# command or its failure, so a test log never shows one.
_SECRETS: set[str] = set()


def is_maskable(value):
    """Whether a secret's value can be masked in output: plain words (the development defaults
    such as "prefect" or "postgres") are left alone, or every mention of the word would go."""
    value = str(value or "")
    return len(value) >= 6 and not value.isalpha()


def register_secret(value):
    """Mask value in everything the harness prints from now on."""
    if is_maskable(value):
        _SECRETS.add(str(value))


def redact(text):
    for secret in sorted(_SECRETS, key=len, reverse=True):
        text = text.replace(secret, "***")
    return text


class DindTarget:
    def __init__(self, name, ssh_port, runtime):
        self.name = name
        self.ssh_port = ssh_port
        self.runtime = runtime

    # ----------------------------------------------------------------- low level
    def _docker(self, args, check=True, timeout=120, stdin=None, stdin_bytes=None):
        print(redact(f"\n[harness] docker {' '.join(args)}"), end="", flush=True)
        if stdin_bytes is not None:
            raw = subprocess.run(["docker", *args], capture_output=True, timeout=timeout, input=stdin_bytes)
            proc = subprocess.CompletedProcess(raw.args, raw.returncode,
                                               raw.stdout.decode(errors="replace"),
                                               raw.stderr.decode(errors="replace"))
        else:
            proc = subprocess.run(
                ["docker", *args],
                capture_output=True,
                text=True,
                timeout=timeout,
                input=stdin,
            )
        if check and proc.returncode != 0:
            raise DindError(redact(
                f"`docker {' '.join(args)}` failed (rc={proc.returncode})\n"
                f"--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}"
            ))
        return proc

    def exec(self, *cmd, user=None, check=True, timeout=120, stdin=None, stdin_bytes=None,
             detach=None):
        """Run CMD in the target, returning its output.

        Shell commands and nested `docker exec`/`docker run` (without stdin) run detached
        (detach=None picks that): on some docker-in-docker hosts an attached `docker exec` returns
        early, with exit code 0 and the rest of its output gone, as soon as the target's own daemon
        starts a container or an exec, while the command carries on inside. So those run with
        `docker exec -d`, writing their output and exit code to files, which are read once the
        command has finished.
        """
        if detach is None:
            detach = stdin is None and stdin_bytes is None and (
                cmd[0] in ("bash", "sh") or list(cmd[:2]) in (["docker", "exec"], ["docker", "run"]))
        if detach:
            return self._exec_detached(cmd, user=user, check=check, timeout=timeout)
        args = ["exec"]
        if stdin is not None or stdin_bytes is not None:
            args.append("-i")
        if user:
            args += ["-u", user]
        args.append(self.name)
        args += list(cmd)
        return self._docker(args, check=check, timeout=timeout, stdin=stdin, stdin_bytes=stdin_bytes)

    def _exec_detached(self, cmd, user=None, check=True, timeout=120):
        print(redact(f"\n[harness] docker exec {self.name} {' '.join(cmd)}"), end="", flush=True)
        base = f"/tmp/harness-exec-{uuid.uuid4().hex}"
        # setsid: the command runs in its own process group (its id in .pid), so a timeout can
        # stop it and everything it started
        script = (f"echo $$ >{base}.pid; {shlex.join(cmd)} </dev/null >{base}.out 2>{base}.err; "
                  f"echo $? >{base}.tmp && mv {base}.tmp {base}.rc")
        start = ["exec", "-d"] + (["-u", user] if user else []) + [self.name, "setsid", "bash", "-c", script]
        started = subprocess.run(["docker", *start], capture_output=True, text=True, timeout=60)
        if started.returncode != 0:
            raise DindError(f"could not start `{redact(' '.join(cmd))}` in {self.name}: {started.stderr}")

        def read(suffix):
            return subprocess.run(["docker", "exec", self.name, "cat", f"{base}.{suffix}"],
                                  capture_output=True, text=True, timeout=60)

        deadline, interval = time.time() + timeout, 0.2
        while True:
            rc = read("rc")
            if rc.returncode == 0 and rc.stdout.strip():
                break
            if time.time() > deadline:
                subprocess.run(["docker", "exec", self.name, "bash", "-c",
                                f"kill -TERM -- -$(cat {base}.pid) 2>/dev/null; rm -f {base}.*"],
                               capture_output=True, timeout=60)
                raise subprocess.TimeoutExpired(cmd, timeout)
            time.sleep(interval)
            interval = min(interval * 1.5, 2.0)
        proc = subprocess.CompletedProcess(list(cmd), int(rc.stdout.strip()),
                                           read("out").stdout, read("err").stdout)
        subprocess.run(["docker", "exec", self.name, "rm", "-f", f"{base}.out", f"{base}.err", f"{base}.rc",
                        f"{base}.pid"], capture_output=True, timeout=60)
        if check and proc.returncode != 0:
            raise DindError(redact(
                f"`{' '.join(cmd)}` failed in {self.name} (rc={proc.returncode})\n"
                f"--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}"
            ))
        return proc

    def run_container(self, *run_args, env=None, check=False, timeout=120):
        """`docker run --rm RUN_ARGS` inside the target, to completion, returning its output.

        ENV ({name: value}) is for secrets such as a database password: never put one in RUN_ARGS
        (`-e PGPASSWORD=...`), because every argument ends up in process listings. The values go
        to the target on stdin, into a 0600 env file that `--env-file` reads and that is removed
        afterwards.
        """
        # named, so a timeout can remove the container too (killing its client does not stop it)
        name = f"harness-run-{uuid.uuid4().hex[:12]}"
        env_file = None
        try:
            if env:
                env_file = f"/tmp/{name}.env"
                for value in env.values():
                    register_secret(value)
                self.exec("sh", "-c", f"umask 077; cat > {env_file}", stdin_bytes=
                          "".join(f"{key}={value}\n" for key, value in env.items()).encode())
                run_args = ("--env-file", env_file, *run_args)
            proc = self.exec("bash", "-c", shlex.join(["docker", "run", "--rm", "--name", name, *run_args]),
                             check=False, timeout=timeout)
        except subprocess.TimeoutExpired:
            self.exec("bash", "-c", f"docker rm -f {name} >/dev/null 2>&1 || true", check=False)
            raise
        finally:
            if env_file:
                self.exec("rm", "-f", env_file, check=False)
        if check and proc.returncode != 0:
            raise DindError(redact(
                f"`docker run {' '.join(run_args)}` failed (rc={proc.returncode})\n"
                f"--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}"
            ))
        return proc

    # ----------------------------------------------------------------- lifecycle
    def create(self, image):
        flags = runtime_mod.run_flags(self.runtime, self.name, self.ssh_port)
        self._docker(["run", *flags, image], timeout=300)

    def remove(self):
        # -v drops the anonymous /var/lib/docker volume so no inner-daemon storage leaks.
        print(f"\n[harness] removing container {self.name}", flush=True)
        subprocess.run(["docker", "rm", "-f", "-v", self.name], capture_output=True, text=True)

    def logs(self, tail=200):
        proc = subprocess.run(
            ["docker", "logs", "--tail", str(tail), self.name],
            capture_output=True,
            text=True,
        )
        return (proc.stdout or "") + (proc.stderr or "")

    # ----------------------------------------------------------------- readiness
    def wait_systemd(self, timeout=180):
        """Block until systemd reports running/degraded (degraded is fine in a container)."""
        deadline = time.time() + timeout
        last = ""
        print(f"\n[harness] waiting for systemd in {self.name} ", end="", flush=True)
        while time.time() < deadline:
            proc = self.exec("systemctl", "is-system-running", check=False, timeout=30)
            state = (proc.stdout or "").strip()
            last = state or (proc.stderr or "").strip()
            if state in ("running", "degraded"):
                return state
            print(".", end="", flush=True)
            time.sleep(3)
        raise DindError(
            f"systemd not ready within {timeout}s (last={last!r})\n{self.logs()}"
        )

    def wait_docker(self, timeout=180):
        """Block until the inner docker daemon answers `docker info`."""
        deadline = time.time() + timeout
        print(f"\n[harness] waiting for docker in {self.name} ", end="", flush=True)
        while time.time() < deadline:
            if self.exec("docker", "info", check=False, timeout=30).returncode == 0:
                return
            print(".", end="", flush=True)
            time.sleep(3)
        raise DindError(f"inner docker daemon not ready within {timeout}s\n{self.logs()}")

    # ----------------------------------------------------------------- bootstrap
    def eth0_ip(self):
        proc = self.exec(
            "bash", "-c", "ip -4 -o addr show eth0 | awk '{print $4}' | cut -d/ -f1"
        )
        ips = (proc.stdout or "").strip().splitlines()
        if not ips:
            raise DindError("could not determine eth0 IP inside the target")
        return ips[0].strip()

    def inject_authorized_key(self, public_key):
        """Install the client public key into deploy@target's authorized_keys (no SSH)."""
        if not public_key.endswith("\n"):
            public_key += "\n"
        script = (
            "set -e; "
            "install -d -m 700 -o deploy -g deploy /home/deploy/.ssh; "
            "cat > /home/deploy/.ssh/authorized_keys; "
            "chmod 600 /home/deploy/.ssh/authorized_keys; "
            "chown deploy:deploy /home/deploy/.ssh/authorized_keys"
        )
        self.exec("bash", "-c", script, stdin=public_key)

    def ssh_auth_diagnostics(self):
        """Target-side context for a failed pubkey auth (sshd journal states the real reason)."""
        checks = [
            ("sshd is-active", ["systemctl", "is-active", "sshd"]),
            ("sshd auth config", ["bash", "-c",
                "grep -RiE 'pubkey|authorizedkeysfile|strictmodes|passwordauth' "
                "/etc/ssh/sshd_config /etc/ssh/sshd_config.d/ 2>/dev/null"]),
            ("home + .ssh perms", ["ls", "-lad", "/home/deploy", "/home/deploy/.ssh"]),
            ("authorized_keys", ["bash", "-c",
                "ls -la /home/deploy/.ssh/authorized_keys 2>&1; "
                "cat /home/deploy/.ssh/authorized_keys 2>&1"]),
            ("pam sshd + nologin", ["bash", "-c",
                "cat /etc/pam.d/sshd; echo '--- nologin files ---'; "
                "ls -la /run/nologin /etc/nologin /var/run/nologin 2>&1"]),
            ("sshd journal (tail)", ["bash", "-c",
                "journalctl -u sshd --no-pager -n 40 2>/dev/null || true"]),
        ]
        out = []
        for label, cmd in checks:
            p = self.exec(*cmd, check=False, timeout=30)
            out.append(f"--- {label} ---\n{(p.stdout or '')}{(p.stderr or '')}".rstrip())
        return "\n".join(out)

    def stack_diagnostics(self, namespace, tail=60):
        """For every service in the stack, dump `docker service ps` + recent logs. Used to
        explain a failed platform deploy (e.g. a service crash-looping)."""
        svcs = self.exec(
            "docker", "service", "ls",
            "--filter", f"label=com.docker.stack.namespace={namespace}",
            "--format", "{{.Name}}", check=False, timeout=30,
        )
        out = []
        for name in (svcs.stdout or "").split():
            ps = self.exec("docker", "service", "ps", "--no-trunc", name, check=False, timeout=30)
            logs = self.exec(
                "docker", "service", "logs", "--no-task-ids", "--tail", str(tail), name,
                check=False, timeout=60,
            )
            out.append(
                f"### {name} :: ps ###\n{(ps.stdout or '')}{(ps.stderr or '')}\n"
                f"### {name} :: logs (tail {tail}) ###\n{(logs.stdout or '')}{(logs.stderr or '')}"
            )
        return "\n".join(out)

    def preload_image(self, image, timeout=300):
        """Transfer a Docker image from the host into the DinD target's local cache.

        If the image is already present inside the target it is skipped. If not on the
        host, it is pulled from Docker Hub there (may fail if rate-limited; the error
        names the image). Uses docker save | docker load — no network from inside the target.
        """
        if self.exec("docker", "image", "inspect", image, check=False, timeout=30).returncode == 0:
            return

        print(f"\n[harness] pulling {image!r} on host ", end="", flush=True)
        pull = subprocess.run(["docker", "pull", image], capture_output=True, text=True)
        if pull.returncode != 0:
            raise DindError(
                f"preload_image: docker pull {image!r} failed on host "
                f"(check rate limits / network):\n{pull.stderr}"
            )

        print(f"\n[harness] streaming {image!r} into target ", end="", flush=True)
        save_proc = subprocess.Popen(["docker", "save", image], stdout=subprocess.PIPE)
        load_proc = subprocess.Popen(
            ["docker", "exec", "-i", self.name, "docker", "load"],
            stdin=save_proc.stdout,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        save_proc.stdout.close()  # allow SIGPIPE to save_proc if load exits early
        _, load_err = load_proc.communicate(timeout=timeout)
        save_rc = save_proc.wait(timeout=10)

        if load_proc.returncode != 0 or save_rc != 0:
            raise DindError(
                f"preload_image({image!r}) failed "
                f"(save rc={save_rc}, load rc={load_proc.returncode}):\n{load_err.decode()}"
            )

    def gateway_ip(self):
        """Return the default gateway IP seen from inside the container (the host bridge IP)."""
        proc = self.exec("bash", "-c", "ip route show default | awk '/default/{print $3; exit}'")
        ip = (proc.stdout or "").strip()
        if not ip:
            raise DindError("could not determine default gateway inside the target")
        return ip

    def configure_registry_mirror(self, mirror_url):
        """Update /etc/docker/daemon.json to use a registry mirror, then restart Docker.

        The mirror is expected to be HTTP (local cache), so the host:port is also added
        to insecure-registries so Docker accepts the HTTP connection.
        """
        insecure_host = mirror_url.removeprefix("http://").removeprefix("https://")
        config = json.dumps(
            {
                "features": {"containerd-snapshotter": False},
                "registry-mirrors": [mirror_url],
                "insecure-registries": [insecure_host],
            },
            indent=2,
        )
        self.exec("bash", "-c", "cat > /etc/docker/daemon.json", stdin=config)
        self.exec("systemctl", "restart", "docker", timeout=30)
        self.wait_docker()

    def swarm_init(self, timeout=120):
        """Init the inner swarm, retrying with an explicit advertise-addr if ambiguous."""
        proc = self.exec("docker", "swarm", "init", check=False, timeout=timeout)
        out = (proc.stdout or "") + (proc.stderr or "")
        if proc.returncode == 0 or "already part of a swarm" in out:
            return
        # Ambiguous address in DinD -> pin to eth0.
        ip = self.eth0_ip()
        proc2 = self.exec(
            "docker", "swarm", "init", "--advertise-addr", ip, check=False, timeout=timeout
        )
        out2 = (proc2.stdout or "") + (proc2.stderr or "")
        if proc2.returncode == 0 or "already part of a swarm" in out2:
            return
        raise DindError(f"`docker swarm init` failed:\n{out}\n--- retry ---\n{out2}")
