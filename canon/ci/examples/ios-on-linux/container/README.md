# Frostline in a Docker container

Use this only when your CI cannot run a job on a VM. It needs an Ubuntu 24.04 arm64 host that meets
[docs/install.md](../../../../../docs/install.md)'s machine requirements, rootful Docker, and `--privileged`: **a privileged
container is root on its host**, so give it a disposable or dedicated machine.

**Of Docker, only the privileged rootful kind is supported.** (An unprivileged Incus or LXD container [serves one
account](../../../../../docs/install.md#one-file-system).) Frostline gives each account its view of the
shared store through an idmapped mount, which the kernel lets only the host's root make: under rootless Podman the
install stops with `failed to attach idmapping` (MEASURED by 2026-12-03, on a kit before 4.38.13). Rootless Docker and narrower capability sets are not
supported either.

```sh
# in this folder, with install-RELEASE.sh, frostline-kit-RELEASE.tar and SHA256SUMS downloaded into it
sudo ./frostline-container.sh                                   # builds the image, starts the box, installs
sudo ./frostline-container.sh frostline frostline up settings   # runs a command in it as its ordinary account
```

To run XCUITests, copy the test products and your Xcode's `Developer` folder in (`docker cp`), add the XCTest files with
`docker exec frostline sh -c 'bash /opt/release/install-*.sh --yes --user ci --xctest-platform /path/Developer'`, then
`frostline test xctest /path/Products`.

MEASURED 2026-12-02, on a kit before 4.38.11, on an 8-vCPU host: image build and install 13 min; `up settings` 17 s; the sample's XCUITest passed
(146 s); the agent drive passed. The volume holds Apple's runtime: never push or share it, or an image committed from a
running container.
