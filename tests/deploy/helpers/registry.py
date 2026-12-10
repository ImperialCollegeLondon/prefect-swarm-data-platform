"""Long-lived local Docker image registry for the DinD test harness.

On first use a plain registry:2 container is started on port 5000. All Docker Hub
images needed by the DinD target are pushed into it once from the host. Subsequent
test sessions reuse the same registry data — no Docker Hub contact at runtime.

Why plain registry (not pull-through proxy)?
  A pull-through proxy fetches manifests from Docker Hub on demand, so the inner
  Docker daemon is still rate-limited by Docker Hub (via the proxy). A plain registry
  fully decouples the DinD target from Docker Hub: images are pushed once from the
  host (which can authenticate) and served locally forever after. It also fixes Docker
  Swarm "No such image: X@sha256:Y" errors that occur when distribution manifests are
  not properly stored (as happens with docker save | docker load).

Manual teardown:
  docker rm -f platform-registry-cache          # stop and remove the container
  docker volume rm platform-registry-cache-data  # wipe the image cache

TEST_REGISTRY_NAME / TEST_REGISTRY_PORT (environment) change the container name / host port,
e.g. to share one registry between several repositories' test suites.
"""

import os
import subprocess

REGISTRY_NAME = os.environ.get("TEST_REGISTRY_NAME", "platform-registry-cache")
REGISTRY_PORT = int(os.environ.get("TEST_REGISTRY_PORT", "5000"))
REGISTRY_IMAGE = "registry:2"


def _docker(*args):
    print(f"\n[harness] running docker {' '.join(args)}", end="", flush=True)
    return subprocess.run(["docker", *args], capture_output=True, text=True)


def _registry_tag(image: str) -> str:
    """Return the localhost:5000/... tag for a Docker Hub image.

    Official images (no namespace, e.g. redis:7) get a library/ prefix so that
    Docker's registry-mirror rewrite finds them at the correct /v2/library/redis/...
    path. Namespaced images (e.g. prefecthq/prefect) keep their namespace.
    """
    if image.startswith("docker.io/"):
        image = image[len("docker.io/"):]
    # rsplit on the last segment to avoid splitting on a registry port
    last_seg = image.split("/")[-1]
    if ":" in last_seg:
        repo, tag = image.rsplit(":", 1)
    else:
        repo, tag = image, "latest"
    if "/" not in repo:
        repo = f"library/{repo}"
    return f"localhost:{REGISTRY_PORT}/{repo}:{tag}"


def ensure_running() -> int:
    """Ensure a plain (non-proxy) registry is running on REGISTRY_PORT.

    If an old pull-through registry container exists it is replaced — pull-through
    registries reject pushes. The data volume is also removed to clear stale proxy
    blobs. Returns the host port.
    """
    proc = _docker(
        "inspect", "--format",
        "{{.State.Running}} {{range .Config.Env}}{{.}}|{{end}}",
        REGISTRY_NAME,
    )
    if proc.returncode == 0:
        parts = proc.stdout.strip().split(" ", 1)
        running = parts[0] == "true"
        env_blob = parts[1] if len(parts) > 1 else ""
        is_proxy = "REGISTRY_PROXY_REMOTEURL" in env_blob
        if running and not is_proxy:
            print(
                f"\n[harness] reusing local registry {REGISTRY_NAME} on port {REGISTRY_PORT}",
                end="", flush=True,
            )
            return REGISTRY_PORT
        reason = "pull-through proxy" if is_proxy else "stopped"
        print(
            f"\n[harness] replacing registry ({reason}), removing old container + volume",
            end="", flush=True,
        )

    _docker("rm", "-f", REGISTRY_NAME)
    _docker("volume", "rm", "-f", f"{REGISTRY_NAME}-data")

    # another plain registry already on the port (e.g. a site's own test cache under another
    # name): use it rather than fail to bind the port
    owners = _docker("ps", "--filter", f"publish={REGISTRY_PORT}", "--format", "{{.Names}}").stdout.split()
    for owner in owners:
        proc = _docker("inspect", "--format", "{{.Config.Image}} {{range .Config.Env}}{{.}}|{{end}}", owner)
        image, _, env_blob = proc.stdout.strip().partition(" ")
        if proc.returncode == 0 and image.startswith("registry:") and "REGISTRY_PROXY_REMOTEURL" not in env_blob:
            print(f"\n[harness] reusing local registry {owner} on port {REGISTRY_PORT}", end="", flush=True)
            return REGISTRY_PORT

    print(
        f"\n[harness] starting local registry {REGISTRY_NAME} on port {REGISTRY_PORT}",
        end="", flush=True,
    )
    subprocess.run(
        [
            "docker", "run", "-d",
            "--name", REGISTRY_NAME,
            "--restart", "unless-stopped",
            "-p", f"{REGISTRY_PORT}:5000",
            "-v", f"{REGISTRY_NAME}-data:/var/lib/registry",
            REGISTRY_IMAGE,
        ],
        check=True,
    )
    return REGISTRY_PORT


def prime_registry(images: list) -> None:
    """Push Docker Hub images into the local registry from the host's image cache.

    For each image:
    1. Pull from Docker Hub on the host if not already present locally.
    2. Tag as localhost:5000/library/image:tag (official) or localhost:5000/ns/image:tag.
    3. Push to the local registry (fast on repeat runs — layers are deduplicated).

    After priming, any docker pull inside the DinD target (which has the registry
    configured as its mirror) is served entirely from local disk with no Docker Hub
    contact. Distribution manifests are properly stored so Docker Swarm can pin
    services by digest.
    """
    for image in images:
        local_tag = _registry_tag(image)

        # Pull on host if the image is not already available locally
        if _docker("image", "inspect", image).returncode != 0:
            print(f"\n[harness] docker pull {image!r} on host", end="", flush=True)
            result = subprocess.run(["docker", "pull", image], capture_output=True, text=True)
            if result.returncode != 0:
                raise RuntimeError(
                    f"prime_registry: docker pull {image!r} failed "
                    f"(check rate limits / network):\n{result.stderr}"
                )

        # Tag for the local registry path
        _docker("tag", image, local_tag)

        # Push to registry (fast on repeat runs — existing layers return immediately)
        print(f"\n[harness] docker push {local_tag}", end="", flush=True)
        result = subprocess.run(
            ["docker", "push", local_tag], capture_output=True, text=True
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"prime_registry: docker push {local_tag!r} failed:\n{result.stderr}"
            )
