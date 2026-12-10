"""test_01: deploy the platform stack with the real install-platform.sh and assert health.

Runs first (pytest-order 1 + filename order): test_02/03 depend on the _prefect service
this test creates.
"""

import pytest
from helpers import ssh, swarm

pytestmark = pytest.mark.order(1)


@pytest.mark.timeout(1500)
def test_platform_deploys_and_is_healthy(target):
    cfg = target.config
    t, ns = target.target, cfg["project"]
    result = target.deploy("install-platform.sh", timeout=1400)
    if result.returncode != 0:
        pytest.fail(
            ssh.format_proc(result, "install-platform.sh")
            + "\n\n=== STACK DIAGNOSTICS ===\n"
            + t.stack_diagnostics(ns)
        )

    swarm.wait_services_healthy(t, namespace=ns, timeout=600)
    swarm.assert_migrate_completed(t, namespace=ns)
    swarm.assert_db_queryable(t, cfg)
    swarm.assert_prefect_healthy(t, cfg)


@pytest.mark.timeout(480)
def test_prefect_background_recovers_automatically_from_a_silent_hang(target):
    """`prefect server services start` has no HTTP health endpoint of its own (unlike the
    `prefect` service), so before this healthcheck existed, Swarm could only notice
    `prefect-background` was dead if the *container* exited - a hung-but-still-running
    process (e.g. it loses its connection to the redis broker it schedules through) would
    leave jobs silently un-scheduled with the task showing as perfectly "Running" forever.

    Simulate exactly that: leave the services process alone and just black-hole its route to
    redis, then confirm the healthcheck notices, Swarm kills and replaces the task, and the
    platform comes back to fully healthy on its own - no manual restart.
    """
    cfg = target.config
    t, ns = target.target, cfg["project"]
    svc = f"{ns}_prefect-background"

    original_cid = swarm.service_container_id(t, svc)
    swarm.wait_container_health(t, original_cid, "healthy", timeout=60)

    swarm.blackhole_redis_hostname(t, original_cid)

    swarm.wait_container_health(t, original_cid, "unhealthy", timeout=220)

    new_cid = swarm.service_container_id(t, svc, timeout=60, exclude_id=original_cid)
    swarm.wait_container_health(t, new_cid, "healthy", timeout=150)

    swarm.wait_services_healthy(t, namespace=ns, timeout=120)
