# `frostline serve`: the one serve

`frostline serve` is the Go process in `canon/go/cli/serve`: `/v2/*` over TLS 1.3 and HTTP/2, a bearer token per client, scoped (`drive`, `install`, `forward`, `admin`). Every team member gets their own serve on their own port, started for them by `sudo frostline team add NAME` through the unit `frostline-serve@NAME` (`canon/stack/kit/systemd`). There is no other serve: the Python serve, the Python remote client and the agent-device endpoint were deleted.

## How a person gets in (no ssh)

1. An admin runs `sudo frostline team add NAME` (or `team invite NAME` for an existing member; both switch NAME's serve on, and nothing else does: an install or upgrade only restarts the serves that are on). It prints a one-time invite, `flinv3:HOST:PORT:...`, valid 24 hours and shown once, and the one install line to run on the laptop. `team invite --revoke ID` withdraws the invite. `sudo systemctl disable --now frostline-serve@NAME` switches a serve off and keeps NAME in the team. A box installed without `--team` has no team: install again with `--team`, then `sudo frostline team add YOU` (your own account) serves your own laptop.
2. On the laptop, run that install line (as your own user). The kit ships one front per system, macOS and Linux on x86_64 and arm64, and the installer picks it by `uname`. It fetches the front from the box (`/v1/install`, then the pinned build), checks it against the box's pinned key, starts it once and logs in with the invite, so there is no separate `frostline login` step. The invite is spent last: unused, it opens only the client downloads (`/v1/client/*`, under the same limit on refused codes as redeeming), and `login` verifies the box's signed manifest with it before redeeming, so a failed install can be run again. The invite carries the serve's key pin, so the laptop never trusts a certificate authority. The box updates the front when the box's kit changes.
3. The invite's token carries `drive`, `install` and `forward`: `frostline up`, `app add`, `look`, `tap` and the other drive verbs, `frostline net forward` and `frostline rn up` then run from the laptop. So do `version` (the laptop's front and the box's build), `ps` (your own devices) and `help` (the laptop's verb set); other commands are box-only and are refused with the reason. `frostline context ls|use|rm` manage saved boxes. MCP (`frostline mcp`, `execute` and `search`) needs the `drive` scope (`serve_scope` of the `mcp` verb), so the invite's token has it, for the member's own devices; a token pinned to a device (`frostline token create --name N --scope drive --device D`) gets MCP for that device only, and a pinned token is never an administrator. A session runs in the member's MCP broker (`frostline-mcp@NAME`), not in serve: serve stays unable to run any program, and the broker carries the token's scopes and pin into the session's Code Mode run policy. Code Mode is on by default (an admin turns it off with `--no-code-mode` at install or `echo off | sudo tee /etc/frostline/run`). To log the laptop in with another token as well, run `frostline login URL --pin PIN --core-key FP --name BOX-agent --token-file FILE` with `--name` so the invite's login is not replaced (URL and PIN: `frostline context ls --json`; FP: the 64 hex digits after the pin in the invite).

`frostline token ls|create|revoke` (the member's own, on the box) manage tokens: `frostline token create --name N --scope drive,install,forward,admin [--device D]... [--ttl 30d]`. The secret is printed once; an admin token is never pinned to devices; a token pinned to a device cannot reach another device's runs through arguments. A revoke ends the token's sessions and tunnels within seconds. Only a direct shell as the member's own Unix account may create or revoke a token (a forced-command key, an MCP child or Code Mode may only look).

## Address, port and who may start it

- A team member's port is their entry in `/etc/frostline/serve-ports`, assigned by `team add` (from 7401). Serve refuses to start without one. A team box's serves listen on the box's tailnet address, else loopback, unless an admin writes one LAN or VPN address into `/etc/frostline/serve-listen` (root's, no port; a public address is refused) and restarts them; `team invite` then names that address. A single-user box with no team can start it by hand (or be installed again with `--team` and use `team add`): `frostline serve [--listen IP:PORT] [--i-understand-public]`, default the box's tailnet address on a `tailscale*` interface, else loopback, port 7400. Anything outside loopback, private and tailnet ranges needs `--i-understand-public`; a host name is refused.
- It starts only when the kit pins a client build (`libexec/frostline-client/<target>.sha256`), and refuses root, the service user and any store another account could read.
- Tokens, the TLS key and the audit log are the member's own files: `~/.config/frostline/serve` and `~/.local/state/frostline/serve`. The unit gives the member a tmpfs home with only those two directories bound in.

## Reaching the box: local / tailnet / your VPN or private network / ssh tunnel

The steps are in `canon/docs/ALPHA-QUICKSTART.md`, under the heading of the same name. In short:

| Route | The serve listens on | The invite names | On the laptop |
|---|---|---|---|
| Local | nothing needed | none | run `frostline` on the box (a shell or ssh) |
| Tailnet | the tailnet address (default) | that address | the install line |
| VPN or private network | the address in `/etc/frostline/serve-listen` | that address (or `--host`) | the install line |
| ssh tunnel | loopback (default without a tailnet) | `team invite NAME --host 127.0.0.1` | `ssh -L`, then the install line; another local port takes `--address 127.0.0.1:PORT` |

`login INVITE --address HOST:PORT` (and the installer's `--address` after the invite) says where this machine reaches the box. It changes the address only: the front still accepts nothing but the invite's pinned key, so no key is ever trusted on first use. A proxy that ends TLS cannot sit between them.

**Public exposure is not supported in 0.1.** No threat model for what a peer reaches before it shows a token (TLS and HTTP/2, the invite and client download routes, the connection limits, which are a mitigation only) has been reviewed. Do not use `--i-understand-public` outside a lab.

## Requirements for outside users

- **Keep the serve on the tailnet, a VPN or private network, or loopback behind an ssh tunnel** (above). Never publish it to the internet.
- **Run it as a member account on a disposable team box**, not as an admin and not as the service user. An app installed or launched through serve runs as the service user.
- **Give outside users `drive` tokens only**, pinned to one device, with a TTL of days. An `install` token lets the person's own app run on the box: the box is then theirs alone.
- **Keep at least 40 GiB free** on the disk that holds the upload spool, and ship the audit log off the box.
- **Use one kit:** the `frostline` front that the MCP broker starts comes from the same kit as the installed `frostline`.

## Files on your machine

With a saved box selected, run commands from the checkout on your machine or CI runner. The front reads `.frostline/project.yaml` for the app name, flow directory and default recipe, stages flows and sends check text from local files. Build locally or through a build service. `frostline app add Demo.app` sends a file manifest and uploads only the SHA-256 blobs the box's cache for your token is missing; the box verifies each blob and assembles an app for the regular install checks. `frostline push Demo.app` also starts the updated build on the device; it needs a previously added shell and rejects native executable and signing changes.

## Forwarding

`frostline net forward [NAME:]PORT [--to HOST:PORT] [--localhost]` on the laptop makes a service on your machine (Metro, a backend) reachable from the device. It needs a token with the `forward` scope. Allow a target first with `frostline net forward allow localhost:PORT`; `forward status` shows whether a tunnel is armed, listening, reconnecting or ended; `forward rm` ends one. The tunnel runs through the box's per-member forward broker (`frostline-forward@NAME`), so serve does not run the lease helper itself (serve execs nothing: an MCP session runs in the member's MCP broker, `frostline-mcp@NAME`). A revoke ends the tunnel. An agent's MCP session has `rn` and `forward` tools that run in its own front on your machine; they act on the session's device (never your default one), end the forwards and the RN session the agent started when the session ends (one you started in their place on the same device is left alone; a call still running is asked to stop first), and, before the first `rn up` or `forward` start on the session's own fresh device (`a-ID`), claim that device for you with `frostline device claim ID` (the ownership record an `up` makes, without starting it: it takes that one device if nobody owns it, never replaces or takes another account's, and the first `rn up` needs no start and end of the device first), and mark an allowlist entry the agent added (`forward allow` and `forward status` show it as added by an agent session; your own CLI keeps using it, and your own `forward allow` of it makes it yours). After a reconnect, open a new application connection: in-flight requests are never replayed.
