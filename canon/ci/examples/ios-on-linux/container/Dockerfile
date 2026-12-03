# Frostline in a container, for CI systems that run jobs only in containers. On a VM runner, install natively instead.
# No Apple file goes into any layer: the iOS runtime is downloaded from Apple at run time into a volume. Never push or
# share that volume, or an image made from a set-up container.
FROM ubuntu:24.04
ENV container=docker
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    systemd systemd-sysv dbus dbus-user-session libpam-systemd sudo kmod procps python3 python3-pil python3-numpy \
    git xz-utils zstd curl ca-certificates iproute2 util-linux binutils mesa-vulkan-drivers libllvm19 nftables
RUN systemctl mask systemd-udevd.service systemd-udevd-kernel.socket systemd-udevd-control.socket \
    systemd-udev-trigger.service systemd-modules-load.service systemd-networkd.service systemd-resolved.service \
    systemd-timesyncd.service getty.target console-getty.service sys-kernel-debug.mount sys-kernel-tracing.mount \
    apt-daily.timer apt-daily-upgrade.timer
# The account's home sits in /var/lib, which the run mounts as one volume: the shared store, the account's published views
# and its state must share one real filesystem (idmapped mounts do not work on the container's overlay, and publishing
# a view is a rename).
RUN useradd -m -d /var/lib/ci -s /bin/bash ci
# the release's installer and kit, downloaded next to this file (SHA256SUMS checked)
COPY SHA256SUMS install-*.sh frostline-kit-*.tar /opt/release/
RUN cd /opt/release && sha256sum -c --ignore-missing SHA256SUMS
STOPSIGNAL SIGRTMIN+3
# Docker's / is private: without a shared one, a device's mounts do not reach the namespace service.
CMD ["/bin/sh", "-c", "mount --make-rshared / && exec /sbin/init"]
