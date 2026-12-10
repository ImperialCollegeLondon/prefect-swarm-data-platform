"""test_02: deploy the example app (examples/hello-pipeline) with the real install-app.sh.

Builds the app's image on the target (tag local-dev, so it is never pulled), deploys it with
`deploy.sh install-app.sh hello` against the platform from test_01, and checks that:
  * the deploy container got only the shared and the app's settings (no platform secret),
  * both flows are registered in the platform's work pool, with no secret in their job variables,
  * a run of each completes on the platform's docker worker: one writes into the app's data
    store, the other reads its database credentials from the Prefect block the deploy saved
    and writes to the app's own database (created by start.sh from APP_DATABASES).
"""

import io
import json
import re
import tarfile
from pathlib import Path

import pytest
from helpers import ssh, swarm
from helpers.config import load_scope
from helpers.dind import is_maskable

pytestmark = pytest.mark.order(2)

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_DIR = REPO_ROOT / "examples" / "hello-pipeline"
DEPLOYMENTS = ("write-to-store/write-to-store", "db-summary/db-summary")
# platform settings that must never reach an app's deploy container
PLATFORM_SECRETS = (
    "POSTGRES_PASSWORD", "PREFECT_DATABASE_PASSWORD", "KEYCLOAK_ADMIN_PASSWORD",
    "KEYCLOAK_DATABASE_PASSWORD", "SSO_CLIENT_SECRET", "SSO_COOKIE_SECRET",
    "PGADMIN_SSO_CLIENT_SECRET", "PLATFORM_ADMIN_PASSWORD", "HELIOPUDDLE_DATABASE_PASSWORD",
    "HELIOPUDDLE_SSO_CLIENT_SECRET", "HELIOPUDDLE_AUTH_SECRET_KEY",
)


def _example_tar():
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        tar.add(EXAMPLE_DIR, arcname="hello-pipeline",
                filter=lambda ti: None if "__pycache__" in ti.name else ti)
    return buf.getvalue()


@pytest.fixture(scope="module")
def app(target):
    t, cfg = target.target, target.config
    if not swarm.platform_is_deployed(t, cfg["project"]):
        pytest.fail("platform stack not present - test_01_platform must run before test_02")
    settings = load_scope("app", "hello")
    image = f"{settings['APP_IMAGE']}:{settings['APP_IMAGE_TAG']}"
    assert settings["APP_IMAGE_TAG"] == "local-dev", "the ci app settings must build the image on the target"

    # build the app's image on the target, as a server-side build would
    t.exec("bash", "-c", "rm -rf /root/hello-build && mkdir -p /root/hello-build")
    t.exec("tar", "-x", "-C", "/root/hello-build", stdin_bytes=_example_tar(), timeout=60)
    t.exec("docker", "build", "-t", image,
           "--build-arg", f"PREFECT_IMAGE_TAG={cfg['raw']['PREFECT_IMAGE_TAG']}",
           "/root/hello-build/hello-pipeline", timeout=900)
    return settings


@pytest.mark.timeout(1200)
def test_example_app_deploys_without_platform_secrets(target, app):
    result = target.deploy("install-app.sh", "hello", timeout=1100)
    if result.returncode != 0:
        pytest.fail(ssh.format_proc(result, "install-app.sh hello"))
    out = result.stdout
    assert "App hello deployed successfully" in out, out[-4000:]

    m = re.search(r"The deploy container gets these variables: (.*)", out)
    assert m, out[-4000:]
    passed = set(m.group(1).split())
    # the app's own settings and secrets, the shared settings and the platform's API ...
    assert {"HELLO_DATABASE_PASSWORD", "HELLO_IMAGE", "DOCKER_NETWORK", "PREFECT_API_URL",
            "PREFECT_DEFAULT_WORK_POOL", "ENV_NAME"} <= passed, passed
    # ... but none of the deploy's own APP_* settings (the registry token) or platform secrets
    assert not {n for n in passed if n.startswith("APP_")}, passed
    assert not passed & set(PLATFORM_SECRETS), passed & set(PLATFORM_SECRETS)
    # and no secret value was printed (the ones that are not plain words, like the defaults
    # "postgres" or "prefect", which appear in the output as names)
    platform = target.config["raw"]
    for name in PLATFORM_SECRETS + ("HELLO_DATABASE_PASSWORD",):
        value = platform.get(name) or app.get(name)
        if is_maskable(value):
            assert value not in out, f"{name} printed by the deploy"


def _deployments(target):
    code = (
        "import json, urllib.request;"
        "req = urllib.request.Request('http://prefect:4200/api/deployments/filter', data=b'{}',"
        " headers={'Content-Type': 'application/json'});"
        "print(json.dumps(json.load(urllib.request.urlopen(req, timeout=30))))"
    ).replace("4200", str(target.config["prefect_port"]))
    proc = swarm._prefect_run(target.target, target.config, code, check=True, timeout=120)
    return json.loads(proc.stdout.strip().splitlines()[-1])


@pytest.mark.timeout(300)
def test_example_flows_are_registered_in_the_work_pool(target, app):
    deployments = {d["name"]: d for d in _deployments(target)}
    for full in DEPLOYMENTS:
        name = full.split("/")[1]
        assert name in deployments, sorted(deployments)
        d = deployments[name]
        assert d["work_pool_name"] == app["PREFECT_DEFAULT_WORK_POOL"], d
        jv = d["job_variables"]
        assert jv["image"] == f"{app['APP_IMAGE']}:{app['APP_IMAGE_TAG']}", jv
        assert jv["networks"] == [app["DOCKER_NETWORK"]], jv
        assert jv["volumes"] == [f"{app['HELLO_DATA_FOLDER']}:/data"], jv
        # flows get their credentials from the block, never from their environment
        assert app["HELLO_DATABASE_PASSWORD"] not in json.dumps(jv), jv


def _run_deployment(target, name, timeout=600):
    code = (
        "from prefect.deployments import run_deployment;"
        f"fr = run_deployment({name!r}, timeout={timeout});"
        "print('STATE', fr.state.type.value, fr.id)"
    )
    proc = swarm._prefect_run(target.target, target.config, code, timeout=timeout + 120, api=True)
    m = re.search(r"STATE (\w+) (\S+)", proc.stdout or "")
    assert m, (proc.stdout or "") + (proc.stderr or "")
    return m.group(1), m.group(2)


@pytest.mark.timeout(900)
def test_example_flow_writes_into_its_data_store(target, app):
    t = target.target
    folder = app["HELLO_DATA_FOLDER"]
    before = t.exec("bash", "-c", f"ls {folder}/hello-*.txt 2>/dev/null | wc -l").stdout.strip()
    state, run_id = _run_deployment(target, DEPLOYMENTS[0])
    assert state == "COMPLETED", f"flow run {run_id} ended {state}"
    after = t.exec("bash", "-c", f"ls {folder}/hello-*.txt 2>/dev/null | wc -l").stdout.strip()
    assert int(after) == int(before) + 1, (before, after)


@pytest.mark.timeout(900)
def test_example_flow_uses_its_database_through_the_block(target, app):
    t, cfg = target.target, target.config
    state, run_id = _run_deployment(target, DEPLOYMENTS[1])
    assert state == "COMPLETED", f"flow run {run_id} ended {state}"
    # the row is in the app's own database, owned by the app's own user
    proc = t.run_container(
        "--network", cfg["network"], "-e", f"PGPASSWORD={app['HELLO_DATABASE_PASSWORD']}",
        cfg["postgres_image"], "psql", "--host=db", f"--username={app['HELLO_DATABASE_USER']}",
        f"--dbname={app['HELLO_DATABASE_NAME']}", "-tAc", "SELECT count(*) FROM greetings",
        timeout=120,
    )
    assert proc.returncode == 0 and int(proc.stdout.strip()) >= 1, proc.stdout + proc.stderr
