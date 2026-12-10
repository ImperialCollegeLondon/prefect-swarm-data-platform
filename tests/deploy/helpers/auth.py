"""Drive the TLS + Keycloak SSO checks against the deployed platform on the DinD target.

The HTTP client side runs in helpers/sso_probe.py inside a throwaway prefect container on the
target (host network, every public host name pinned to the target's eth0 IP, where the swarm
ingress publishes traefik's 80/443) - i.e. exactly what a browser or API client on the server's
network would see.
"""

import json
import uuid
from pathlib import Path

from .dind import redact, register_secret

PROBE = (Path(__file__).resolve().parent / "sso_probe.py").read_text()
RESULT_PREFIX = "SSO_PROBE_RESULT="


class Hosts:
    """Public host names, and the base URL of each app: every app is on PLATFORM_HOST_NAME under
    its own path (homepage at the root); SSO_EXTRA_HOSTS are other apps' own host names."""

    def __init__(self, config):
        raw = config["raw"]
        self.platform = raw["PLATFORM_HOST_NAME"]
        base = f"https://{self.platform}"
        self.homepage = base
        self.prefect = base + raw["PREFECT_PATH"]
        self.pgadmin = base + raw["PGADMIN_PATH"]
        self.proxy = base + raw["PROXY_PATH"]
        self.keycloak = base + raw["KEYCLOAK_PATH"]
        self.files = base + raw["FILES_PATH"]
        self.extra = [h for h in raw.get("SSO_EXTRA_HOSTS", "").split(",") if h]
        self.realm = raw["KEYCLOAK_REALM"]

    @property
    def all(self):
        return [self.platform, *self.extra]

    @property
    def token_url(self):
        return f"{self.keycloak}/realms/{self.realm}/protocol/openid-connect/token"

    @property
    def login_url_prefix(self):
        return f"{self.keycloak}/realms/{self.realm}/protocol/openid-connect/auth"


def app_dir(config):
    return f"{config['raw']['PLATFORM_SHARED_STORAGE_ON_HOST']}/app"


def self_signed_cert_path(config):
    return f"{config['raw']['PLATFORM_SHARED_STORAGE_ON_HOST']}/certs/tls.crt"


def run_probe(target, config, steps, ca_file=None, timeout=300):
    """Run probe steps on the target; returns the list of per-step results.

    ca_file: path ON THE TARGET of the certificate to trust (TLS is verified against it), or
    None to skip verification.
    """
    hosts = Hosts(config)
    ip = target.eth0_ip()
    # the probe script and its steps (which hold passwords and client secrets) go in a root-only
    # folder on the target, mounted into the probe container: never on a command line
    work = f"/root/sso-probe-{uuid.uuid4().hex}"
    target.exec("bash", "-c", f"install -d -m 0700 {work} && cat > {work}/probe.py", stdin=PROBE)
    target.exec("bash", "-c", f"umask 077 && cat > {work}/steps.json",
                stdin=json.dumps({"verify": "/ca.crt" if ca_file else False, "steps": steps}))
    args = ["--network", "host", "-v", f"{work}:/probe:ro"]
    for h in hosts.all:
        args += ["--add-host", f"{h}:{ip}"]
    if ca_file:
        args += ["-v", f"{ca_file}:/ca.crt:ro"]
    args += [config["prefect_image"], "python", "/probe/probe.py", "/probe/steps.json"]
    try:
        proc = target.run_container(*args, timeout=timeout)
    finally:
        target.exec("rm", "-rf", work, check=False)
    for line in (proc.stdout or "").splitlines():
        if line.startswith(RESULT_PREFIX):
            results = json.loads(line[len(RESULT_PREFIX):])
            for r in results:
                if isinstance(r, dict):
                    register_secret(r.get("access_token"))
                    if isinstance(r.get("json"), dict):
                        register_secret(r["json"].get("access_token"))
                        register_secret(r["json"].get("refresh_token"))
            return results
    raise AssertionError(redact(
        f"sso probe produced no result (rc={proc.returncode})\n{proc.stdout}\n{proc.stderr}"
    ))


def keycloak_cli(target, config, *args, timeout=600):
    """Run the operator tool keycloak.sh deployed in the app dir (as root, like an admin)."""
    proc = target.exec("bash", f"{app_dir(config)}/keycloak.sh", *args, check=False, timeout=timeout)
    if proc.returncode != 0:
        raise AssertionError(redact(f"keycloak.sh {' '.join(args)} failed\n{proc.stdout}\n{proc.stderr}"))
    out = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else ""
    if args and args[0] == "create-api-client":
        register_secret(out)
    return out


def admin_step(config, method, path, body=None):
    raw = config["raw"]
    hosts = Hosts(config)
    return {
        "kind": "admin", "base": hosts.keycloak, "user": raw["KEYCLOAK_ADMIN_USER"],
        "password": raw["KEYCLOAK_ADMIN_PASSWORD"], "realm": hosts.realm, "method": method,
        "path": path, "json": body,
    }


def forwarded_headers(body):
    """{header: value} for the X-Auth-Request-* / Authorization lines traefik/whoami echoes."""
    out = {}
    for line in body.splitlines():
        name, sep, value = line.partition(":")
        if sep and (name.startswith("X-Auth-Request-") or name == "Authorization"):
            out[name] = value.strip()
    return out
