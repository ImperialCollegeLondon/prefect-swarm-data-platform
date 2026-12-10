"""Assertions about the deployed platform, all driven through `docker exec <target> ...`.

Health is mostly encoded by swarm task state: the `db`, `prefect` and `prefect-background`
services are healthchecked, so they only reach Running once actually healthy.
"""

import time

# Services that legitimately do not sit at N/N replicas:
#   *_migrate : a run-once task (sleep 80 && db upgrade) that exits 0 -> shows 0/1 when done
#   *_gantry  : replicas 0, triggered by the cron service
RUN_ONCE_SUFFIXES = ("_migrate",)
ZERO_REPLICA_SUFFIXES = ("_gantry",)

# Services that MUST be fully up for the platform to be considered healthy.
REQUIRED_SUFFIXES = (
    "_db",
    "_redis",
    "_prefect",
    "_prefect-background",
    "_prefect-worker",
    "_reverse-proxy",
    "_keycloak",
    "_oauth2-proxy",
    "_apikey-auth",
    "_pgadmin_service",
    "_homepage",
)


def _parse_replicas(replicas):
    """'1/1', '2/2', '0/1', '1/1 (max 1 per node)' -> (running, desired)."""
    head = replicas.split()[0]
    running, _, desired = head.partition("/")
    return int(running), int(desired)


def service_states(target, namespace):
    proc = target.exec(
        "docker", "service", "ls",
        "--filter", f"label=com.docker.stack.namespace={namespace}",
        "--format", "{{.Name}}\t{{.Replicas}}\t{{.Mode}}",
    )
    states = []
    for line in (proc.stdout or "").strip().splitlines():
        parts = line.split("\t")
        if len(parts) >= 3:
            states.append((parts[0], parts[1], parts[2]))
    return states


def platform_is_deployed(target, namespace):
    """True once the platform stack exists (used as a precondition by the pipeline tests)."""
    names = [n for n, _, _ in service_states(target, namespace)]
    return any(n.endswith("_prefect") for n in names)


def _format_states(states):
    return "\n".join(f"  {n:50s} {r:20s} {m}" for n, r, m in states) or "  (no services)"


def diagnose(target, namespace):
    out = ["=== docker service ls ===", _format_states(service_states(target, namespace))]
    for name, replicas, _mode in service_states(target, namespace):
        running, desired = _parse_replicas(replicas)
        if name.endswith(ZERO_REPLICA_SUFFIXES):
            continue
        if running != desired:
            ps = target.exec(
                "docker", "service", "ps", "--no-trunc", name, check=False, timeout=60
            )
            out.append(f"=== docker service ps {name} ===\n{ps.stdout}{ps.stderr}")
    return "\n".join(out)


def wait_services_healthy(target, namespace, timeout=600, interval=10):
    """Poll until every replicated (non run-once, non zero-replica) service is N/N and all
    required services are present. Raises AssertionError with diagnostics on timeout."""
    deadline = time.time() + timeout
    states = []
    while time.time() < deadline:
        states = service_states(target, namespace)
        names = [n for n, _, _ in states]
        all_full = bool(states)
        for name, replicas, _mode in states:
            if name.endswith(RUN_ONCE_SUFFIXES) or name.endswith(ZERO_REPLICA_SUFFIXES):
                continue
            running, desired = _parse_replicas(replicas)
            if desired == 0 or running != desired:
                all_full = False
                break
        have_required = all(
            any(n.endswith(suffix) for n in names) for suffix in REQUIRED_SUFFIXES
        )
        if all_full and have_required:
            return states
        time.sleep(interval)
    raise AssertionError(
        f"platform services not healthy within {timeout}s:\n{diagnose(target, namespace)}"
    )


def assert_migrate_completed(target, namespace, timeout=300, interval=10):
    """The prefect DB migrate job must reach Complete (and never end Failed/Rejected)."""
    svc = f"{namespace}_migrate"
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        proc = target.exec(
            "docker", "service", "ps", svc,
            "--format", "{{.CurrentState}}", check=False, timeout=60,
        )
        last = (proc.stdout or "").strip()
        lowered = last.lower()
        if "complete" in lowered:
            return
        if "failed" in lowered or "rejected" in lowered:
            raise AssertionError(f"{svc} task failed:\n{last}\n{proc.stderr}")
        time.sleep(interval)
    raise AssertionError(f"{svc} did not complete within {timeout}s (last states: {last!r})")


def assert_db_queryable(target, config, timeout=180, interval=5):
    """Throwaway psql SELECT 1 against the db service on the platform network."""
    deadline = time.time() + timeout
    proc = None
    while time.time() < deadline:
        proc = target.run_container(
            "--network", config["network"],
            "-e", f"PGPASSWORD={config['postgres_password']}",
            config["postgres_image"],
            "psql", "--host=db", f"--username={config['postgres_user']}",
            "--dbname=postgres", "-t", "-c", "SELECT 1",
            check=False, timeout=90,
        )
        if proc.returncode == 0 and "1" in (proc.stdout or ""):
            return
        time.sleep(interval)
    raise AssertionError(
        f"db not queryable within {timeout}s\n{(proc.stdout or '')}{(proc.stderr or '')}"
    )


def _prefect_run(target, config, code, check=False, timeout=120, api=False):
    """Run python CODE in the prefect image on the platform network; with api=True as a client
    of the platform's Prefect API (PREFECT_API_URL set)."""
    env = ["-e", f"PREFECT_API_URL=http://prefect:{config['prefect_port']}/api"] if api else []
    return target.run_container(
        "--network", config["network"], *env,
        config["prefect_image"],
        "python", "-c", code,
        check=check, timeout=timeout,
    )


def assert_prefect_healthy(target, config, timeout=300, interval=10):
    """Poll http://prefect:<port>/api/health from a throwaway prefect container."""
    code = (
        "import urllib.request,sys;"
        f"r=urllib.request.urlopen('http://prefect:{config['prefect_port']}/api/health',timeout=10);"
        "sys.exit(0 if r.status==200 else 1)"
    )
    deadline = time.time() + timeout
    proc = None
    while time.time() < deadline:
        proc = _prefect_run(target, config, code)
        if proc.returncode == 0:
            return
        time.sleep(interval)
    raise AssertionError(
        f"prefect /api/health not OK within {timeout}s\n{(proc.stdout or '')}{(proc.stderr or '')}"
    )


def prefect_deployment_count(target, config, timeout=120):
    """Number of Prefect deployments via REST POST /api/deployments/filter."""
    code = (
        "import urllib.request,json;"
        "req=urllib.request.Request("
        f"'http://prefect:{config['prefect_port']}/api/deployments/filter',"
        "data=b'{}',headers={'Content-Type':'application/json'});"
        "print(len(json.load(urllib.request.urlopen(req,timeout=30))))"
    )
    proc = _prefect_run(target, config, code, check=True, timeout=timeout)
    return int((proc.stdout or "0").strip().splitlines()[-1])


def service_container_id(target, service_name, timeout=60, interval=3, exclude_id=None):
    """Container ID of the (single) running task for a swarm service, via the
    `com.docker.swarm.service.name` label docker stamps onto every task container.

    `exclude_id` waits specifically for a *different* container than the one given - used
    to confirm Swarm actually replaced a task rather than catching the old container in the
    brief window before it's torn down.
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        proc = target.exec(
            "docker", "ps", "-q",
            "--filter", f"label=com.docker.swarm.service.name={service_name}",
            check=False, timeout=30,
        )
        candidates = [c for c in (proc.stdout or "").strip().splitlines() if c != exclude_id]
        if candidates:
            return candidates[0]
        time.sleep(interval)
    raise AssertionError(f"no running container found for service {service_name} within {timeout}s")


def container_health_status(target, container_id):
    """'healthy' / 'unhealthy' / 'starting', or '' if the container has no healthcheck."""
    proc = target.exec(
        "docker", "inspect", container_id,
        "--format", "{{if .State.Health}}{{.State.Health.Status}}{{end}}",
        check=False, timeout=30,
    )
    return (proc.stdout or "").strip()


def wait_container_health(target, container_id, want, timeout=180, interval=5):
    deadline = time.time() + timeout
    status = None
    while time.time() < deadline:
        status = container_health_status(target, container_id)
        if status == want:
            return
        time.sleep(interval)
    raise AssertionError(
        f"container {container_id} did not reach health status {want!r} within {timeout}s "
        f"(last status: {status!r})"
    )


def blackhole_redis_hostname(target, container_id):
    """Make `redis` unresolvable-to-nowhere from inside `container_id`, without killing
    anything. This simulates the failure mode the healthcheck exists for: the services
    process stays up (killing it outright takes the whole container down via the
    `/bin/sh -c "sleep 80 && ..."` wrapper, which `restart_policy` already handles on its
    own) but can no longer reach the broker it schedules through, so jobs silently stop
    without the container ever exiting.
    """
    target.exec(
        "docker", "exec", container_id,
        "sh", "-c", "echo '10.255.255.1 redis' >> /etc/hosts",
    )
