# AlmaLinux 9 target that mimics an RHEL-like production server: systemd as PID 1,
# Docker CE (so the deploy can run `docker swarm`/`docker stack`), an sshd the harness
# connects to, and a passwordless-sudo `deploy` user the operator role is played by.
#
# The image is identical for both runtimes (sysbox / privileged). All cgroup/tmpfs
# differences live in helpers/runtime.py:run_flags(), never here.
FROM almalinux:9

# Base tooling the deploy scripts and the harness need on the target.
#   rsync          - deploy.sh copies files with rsync over ssh
#   iproute        - `ip` for the swarm --advertise-addr fallback
#   procps-ng      - ps, used by various health checks
#   python3        - set_env_var.py is host-side, but handy to have on target too
#   hostname       - scripts read /etc/hostname via `cat`, but `hostname` is referenced
#   sudo/openssh   - operator deploy flow (ssh in, sudo work.sh)
RUN dnf -y install dnf-plugins-core \
    && dnf -y install \
        systemd systemd-sysv \
        openssh-server openssh-clients \
        sudo rsync iproute procps-ng which python3 hostname \
        ca-certificates tar findutils gzip \
    && dnf config-manager --add-repo https://download.docker.com/linux/centos/docker-ce.repo \
    && dnf -y install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin \
    && dnf clean all

# Use the classic overlay2 graphdriver, not Docker 29's default containerd image store.
# The containerd overlayfs snapshotter cannot convert AUFS-style whiteouts (.wh.*) to
# overlay whiteout devices in this nested/privileged context (mknod EPERM), which breaks
# extraction of images like prefect/pgadmin. The classic overlay2 graphdriver handles them.
RUN mkdir -p /etc/docker \
    && printf '{\n  "features": { "containerd-snapshotter": false }\n}\n' > /etc/docker/daemon.json

# Let the inner dockerd start container networking even though br_netfilter's
# /proc/sys/net/bridge/bridge-nf-call-iptables is absent (it is unavailable under sysbox).
# Docker 29 hard-errors on this by default; the error message itself names this escape hatch.
# Affects every `docker run` the deploy does (db checks, backups, restore, assertions).
RUN mkdir -p /etc/systemd/system/docker.service.d \
    && printf '[Service]\nEnvironment=DOCKER_IGNORE_BR_NETFILTER_ERROR=1\n' \
        > /etc/systemd/system/docker.service.d/br-netfilter.conf

# Enable the services that must be up from boot.
RUN systemctl enable docker.service sshd.service

# Generate host keys at build so sshd starts instantly and the host key is stable from
# boot (makes the harness's ssh-keyscan deterministic).
RUN ssh-keygen -A

# Local-only NSS + a permissive PAM *account* stage for this throwaway test host.
#
# Under sysbox the default account stack fails for the deploy user - "Access denied ... by PAM
# account configuration" (sshd) and "PAM account management error: Authentication service
# cannot retrieve authentication info" (sudo, and `su` which the install scripts use heavily).
# It behaves differently than the privileged runtime and cannot be reproduced locally. The
# deploy scripts only need ssh/sudo/su to work with the local users, so:
#   * resolve users/groups/shadow from local files only (drop the sss/systemd NSS sources that
#     misbehave under sysbox; also speeds up every getpwnam the scripts do), and
#   * short-circuit account management with pam_permit in the shared system-auth/password-auth
#     stacks that sshd, sudo and su all include for `account`.
RUN sed -ri 's/^(passwd|group|shadow):.*/\1: files/' /etc/nsswitch.conf \
    && sed -i '1i account     sufficient    pam_permit.so' /etc/pam.d/system-auth \
    && sed -i '1i account     sufficient    pam_permit.so' /etc/pam.d/password-auth

# The "operator": deploy@target. In wheel (sudo) + docker groups. Key is injected at
# runtime by the harness via `docker exec` into authorized_keys (no key baked in).
RUN useradd -m -s /bin/bash -G wheel,docker deploy \
    && echo 'deploy:deploy' | chpasswd \
    && install -d -m 0700 -o deploy -g deploy /home/deploy/.ssh

# Passwordless sudo for exactly the remote work script deploy.sh always lands at
# ($TMP_DIR/work.sh == /tmp/deploy-<PROJECT_NAME>/work.sh, see deploy.sh); the harness passes it.
ARG WORK_SCRIPT=/tmp/deploy-swarm-data-platform/work.sh
RUN printf "deploy ALL=(ALL) NOPASSWD: %s\n" "$WORK_SCRIPT" \
        > /etc/sudoers.d/deploy \
    && chmod 0440 /etc/sudoers.d/deploy

# Mask units that are meaningless or fail inside a container so systemd boots cleanly
# under both the sysbox and privileged runtimes.
RUN systemctl mask \
        systemd-udevd.service \
        systemd-udevd-kernel.socket \
        systemd-udevd-control.socket \
        systemd-udev-trigger.service \
        systemd-firstboot.service \
        systemd-logind.service \
        getty.target \
        console-getty.service \
        getty@.service \
        dnf-makecache.service \
        dnf-makecache.timer

# Graceful systemd shutdown on `docker stop`.
STOPSIGNAL SIGRTMIN+3

ENTRYPOINT ["/sbin/init"]
