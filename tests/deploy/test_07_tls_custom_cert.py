"""test_07: deploying with an existing certificate (TLS_CERT_FILE / TLS_KEY_FILE).

Runs last because it redeploys the platform. The operator's certificate lives at a root-only
path on the server; the deploy must refuse anything missing, mismatched, expired or not
covering every public host name - before touching the running stack - and serve a valid one.
"""

import pytest
from helpers import auth, secrets, ssh, swarm
from helpers.config import env_file

pytestmark = pytest.mark.order(7)

CERT_DIR = "/etc/platform-test-certs"
CI_ENV = env_file("platform.env")

EXPIRED_CERT_PY = """
import datetime, sys
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
hosts = sys.argv[1].split(",")
key = ec.generate_private_key(ec.SECP256R1())
name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hosts[0])])
now = datetime.datetime.now(datetime.timezone.utc)
cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=30))
        .not_valid_after(now - datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(h) for h in hosts]), critical=False)
        .sign(key, hashes.SHA256()))
open("/out/expired.crt", "wb").write(cert.public_bytes(serialization.Encoding.PEM))
open("/out/expired.key", "wb").write(key.private_bytes(serialization.Encoding.PEM,
    serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
"""


def _tls_tool(t, cfg, *args):
    return t.run_container(
        "--user", "0", "-v", f"{CERT_DIR}:/out",
        "-v", f"{auth.app_dir(cfg)}/config/tls/tls_cert.py:/tls_cert.py:ro",
        cfg["prefect_image"], "python", "/tls_cert.py", *args, check=True, timeout=180,
    )


@pytest.fixture(scope="module")
def certs(target):
    t, cfg = target.target, target.config
    if not swarm.platform_is_deployed(t, cfg["project"]):
        pytest.fail("platform stack not present - test_01_platform must run before test_07")
    hosts = ",".join(auth.Hosts(cfg).all)
    # root-only directory, like /etc/pki/tls/private: appuser (who runs start.sh) cannot read it
    t.exec("bash", "-c", f"rm -rf {CERT_DIR} && install -d -m 0700 -o root -g root {CERT_DIR}")
    _tls_tool(t, cfg, "generate", "--cert", "/out/good.crt", "--key", "/out/good.key", "--hosts", hosts)
    _tls_tool(t, cfg, "generate", "--cert", "/out/other.crt", "--key", "/out/other.key",
              "--hosts", "some-other-host.example.com")
    t.run_container("--user", "0", "-v", f"{CERT_DIR}:/out", cfg["prefect_image"],
           "python", "-c", EXPIRED_CERT_PY, hosts, check=True, timeout=180)
    assert t.exec("su", "-s", "/bin/bash", "-c", f"cat {CERT_DIR}/good.key", cfg["raw"]["DEPLOY_USER"],
                  check=False).returncode != 0, "test cert dir should be unreadable by appuser"

    ci_env = CI_ENV.read_bytes()
    yield {
        "good": (f"{CERT_DIR}/good.crt", f"{CERT_DIR}/good.key"),
        "wrong_hosts": (f"{CERT_DIR}/other.crt", f"{CERT_DIR}/other.key"),
        "key_mismatch": (f"{CERT_DIR}/good.crt", f"{CERT_DIR}/other.key"),
        "expired": (f"{CERT_DIR}/expired.crt", f"{CERT_DIR}/expired.key"),
        "missing": (f"{CERT_DIR}/nope.crt", f"{CERT_DIR}/nope.key"),
    }
    CI_ENV.write_bytes(ci_env)


def _served_cert(target, host):
    return auth.run_probe(target.target, target.config, [{"kind": "cert", "host": host}])[0]


def _file_sha256(t, path):
    proc = t.exec("bash", "-c", f"grep -v -- '-----' {path} | base64 -d | sha256sum")
    return proc.stdout.split()[0]


def _deploy_with(target, cert, key):
    secrets.set_ci_env("TLS_CERT_FILE", cert)
    secrets.set_ci_env("TLS_KEY_FILE", key)
    return target.deploy("install-platform.sh", timeout=1400)


@pytest.mark.parametrize("case,reason", [
    ("missing", "missing or invalid"),
    ("wrong_hosts", "do not cover"),
    ("key_mismatch", "does not match"),
    ("expired", "expired"),
])
@pytest.mark.timeout(900)
def test_invalid_certificate_fails_deploy_and_leaves_platform_running(target, certs, case, reason):
    host = target.config["raw"]["PLATFORM_HOST_NAME"]
    before = _served_cert(target, host)["sha256"]

    result = _deploy_with(target, *certs[case])
    output = result.stdout + result.stderr
    assert result.returncode != 0, f"deploy with a {case} certificate should fail\n{output[-3000:]}"
    assert reason in output, output[-3000:]
    assert "not deploying" in output, output[-3000:]

    # failed before `docker stack deploy`, so the running platform still serves the old cert
    assert _served_cert(target, host)["sha256"] == before


@pytest.mark.timeout(1500)
def test_valid_certificate_is_served_on_every_host(target, certs):
    t, cfg = target.target, target.config
    cert, key = certs["good"]
    result = _deploy_with(target, cert, key)
    if result.returncode != 0:
        pytest.fail(ssh.format_proc(result, "install-platform.sh") + "\n\n" + t.stack_diagnostics(cfg["project"]))
    swarm.wait_services_healthy(t, namespace=cfg["project"], timeout=600)

    want = _file_sha256(t, cert)
    for host in auth.Hosts(cfg).all:
        assert _served_cert(target, host)["sha256"] == want, host

    # and SSO still works end to end over the new certificate (trusting only it)
    prefect = auth.Hosts(cfg).prefect
    login, = auth.run_probe(t, cfg, [{"kind": "login", "session": "b", "url": f"{prefect}/",
                                      "username": "test", "password": "test"}], ca_file=cert)
    assert login.get("ok") and login["final"]["status"] == 200, login
