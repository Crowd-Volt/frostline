# `frostline serve`: experimental, off by default

`canon/stack/tools/frostline_serve.py` is the https endpoint the remote client (`canon/remote/frostline`) can talk to. Its tokens are scoped (`drive`, `install`, `admin`) and it keeps per-token areas, an audit log and one verb table. Its design is in `DESIGN.md`. It has had four security reviews (`inbox/root/REVIEW-*serve*`).

**Status: experimental.** Nothing starts it: there is no unit and no kit wiring. Run it by hand if you mean to.

## Requirements

- **Listen on loopback only**, behind a TLS proxy (cloudflared, nginx, Caddy) that enforces:
  - header and body timeouts;
  - a per-client connection limit.

  Serve's own idle-connection defence (review 3 T1) is a mitigation only. It held at about 400 idle connects a second and failed near 2,000 in review 4. Never use `--i-understand-public` for outside users.
- **Run serve as a member account on a disposable team box**, not as an admin and not as the service user. An app installed or launched through serve runs as the service user. On a single-user box that is the serving account, so `install` is a boundary only on a team box served by a member.
- **Keep `--view` off**, or use it only with pinned tokens.
- **Keep at least 40 GiB free on the spool's disk**, checked daily, and set `FROSTLINE_SERVE_SPOOL_GB=5`.
- **Use one kit:** serve's `frostline_mcp.py` must come from the same kit as the installed `frostline`.
- **Ship the audit log** (`~/.config/frostline-serve/audit*.jsonl`) off the box.

## Tokens for outside users

- **`drive` only:** pinned to one device, with a TTL of days. Review 4 F4 (concurrent output reservations of two tokens could pass the disk floor) is fixed here (reservations in flight count); keep one outside `drive` token per box until a reviewer has checked F4.
- **`install` tokens:** review 4 F1–F3 are fixed here:
  - F1: writers below the disk floor;
  - F2: the `add` cap (live apps per token);
  - F3: the per-receive walk of the upload area.

  Still, give an outside user an `install` token only when their own app must run there, and then the box is theirs alone
  (review 4, item 8). `token create --scope install` keeps refusing unless you pass `--i-know-install-is-experimental`
  until the release notes lift it.
- **Never for outside users:** `admin`, `flb`, source sync, or an unpinned `drive` token. MCP `record` is refused in code for
  scoped (non-admin) tokens.
- **Still owed before the first outside token** (review 4, item 12): one admin run of serve on the release that will serve, and
  MCP `record` followed by `/v1/files` on its output with an admin token. The member run (27 of 27, 4.37.4) is the author's,
  not checked by the reviewer.
- **After a revoke:** read the revoke output (it lists anything it could not remove), then run `frostline down` on the device. MCP children are not killed with the session.
