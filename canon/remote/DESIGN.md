# Remote client: one `frostline` on any laptop, many endpoints (lab 4, 2026-11-17)

**Goal (founder):** CLI and MCP both work from a developer's laptop against a Frostline box. Frostline is an OSS app, so it must work for people who only have an https endpoint, not just ssh.

## 1. One client, endpoints as contexts (Docker-context style)
- **Contexts:**
  - `frostline context add NAME local | ssh://user@host | https://host[:port] [--token-file F]`;
  - `frostline context use NAME`; `frostline context ls`;
  - `--context NAME` on any verb; env `FROSTLINE_HOST` (+ `FROSTLINE_TOKEN`) for CI.
- **The same verbs on every endpoint.** Files on the laptop are handled for the user:
  - `add ./My.app|.zip|.tar.gz` uploads, then adds;
  - `up ./My.app` adds, then ups;
  - `screenshot out.png`, `record DIR` (and `--background` / `--stop`), `motion stop DIR`, `report --out`, `test --junit` and `logs` land on the laptop;
  - `flb build ./src` syncs the tree (rsync, .gitignore) and builds on the box;
  - `view` forwards the viewer port and prints the local URL.
- **MCP:** `frostline mcp --context NAME` runs a local MCP proxy. Tool arguments that name laptop paths (add source, record/strip dirs, screenshot path) are uploaded or fetched for the agent.
- **Defaults:** device = the member's own name on a team box (`--device` overrides).
- **Errors say which:**
  - box unreachable;
  - kit version differs from the client (warn; refuse only across major formats);
  - account not in `frostline-users`, with the admin's one line;
  - token rejected or out of scope.
- **Code:** the transport is an interface (`run(argv, stdin, stdout)`, `put(file)`, `get(path)`, `version()`). LocalTransport and SshTransport now; HttpsTransport drops in. The file mapping lives above it, once.

## 2. ssh transport (first, no server change)
- **Transport:** plain ssh to the member's existing account, one ControlMaster connection per context (short socket path: macOS/Linux limit 104/108 bytes). Remote verbs run the box's own `frostline` (the multi-user client, #438/#443 staging) as that member.
- **Cost (MEASURED, a client machine → team box through the main-lab jump, mux warm, 4.37.3):**

  | call | time |
  |---|---|
  | ssh round trip | 33 ms |
  | `frostline --version` | 169 ms |
  | tap | 274 ms (on-box CLI ~250 ms) |
  | screenshot (53 KB) | 214 ms |
  | ui-tree | 297 ms |

  ssh adds ~30 ms per call; the CLI start dominates (the next win is a warm on-box helper, not the transport).
- **Security:** grants nothing new. Same account, same keys, same `frostline-users` rules; no daemon, no port, no credential.

## 3. https transport: `frostline serve` (later; the Simlock gateway #670 is the seed)
- **Process:** a daemon in front of the existing CLI on the box, loopback by default.
- **API:** versioned HTTP (`/v1/...`):
  - JSON verbs mirror the CLI;
  - websocket/streams for view (serve-sim AVCC + input, as #670 already proxies), record frames, logs;
  - upload (apps, source tarballs, chunked and resumable) and artifact download URLs (screenshots, recordings, reports).
- **MCP:** served directly as streamable HTTP at `/mcp` with a bearer token, so any agent adds it with one line and no local install. The local proxy mode stays for laptop file paths.
- **Tokens:** `frostline token create --scope drive|install|build|admin --devices N --ttl 8h [--device NAME]`.
  - Scoped, with device and time quotas.
  - Stored as sha256 only (as `frostline view` and #670 do).
  - `token ls/revoke`; an audit log line per call (who, verb, device, result; never typed text).

## 4. Tenancy, honestly
- **Team mode is not a security boundary** (members' code can read shared state and take over devices; isolation v2 = 39-62 eng days). So the sellable shape now is **one tenant per box/VM**, with tokens in front.
- **Token holder, one-tenant box:**
  - can: drive the devices and apps its scope names, upload apps, build;
  - cannot: get a shell, read host files outside the API, or reach other boxes.
  - An `admin` token can do everything the service user can.
- **Several tenants on one box:** only after isolation v2. Until then, a token for tenant A on a shared box can reach B's devices and data through app code, and we say so in the docs.

## 5. TLS and exposure
- Default listen is 127.0.0.1, never 0.0.0.0 without `--i-understand-public` (the view's rule).
- Recommended: Tailscale, a Cloudflare tunnel, or a reverse proxy with TLS. Built-in TLS (`--tls-cert/--tls-key`, ACME later) after.

## 6. A hosted pool (not building it)
- It would add: an allocator (a box or VM per customer from a golden image, ~11 min fresh install or minutes from an image), idle deallocate, a front door that mints tokens per box, billing and quotas.
- The client does not change: it gets an https context.

## 7. Order and sizes (engineer-days, one agent; INFERRED)
| step | days |
|---|---|
| **ssh first cut**: contexts, add/up/tap/ui-tree/screenshot/record/mcp proxy, errors (today, below) | 1 |
| ssh complete: every verb's file mapping, flb sync, view forward, motion/report/test/logs, macOS check, docs | 2-3 |
| `frostline serve` + HttpsTransport: verbs, upload, artifacts, view/record streams | 4-6 |
| tokens: scopes, quotas, revoke, audit | 2-3 |
| `/mcp` streamable HTTP + local proxy over https | 2 |
| TLS + exposure docs, packaging (single file, `pipx`/brew later) | 1-2 |
| **total to a sellable one-tenant https endpoint** | **~12-17** |
