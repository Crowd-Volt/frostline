# The Frostline laptop client

The Frostline laptop client is an optional command for your Mac or Linux laptop. It talks to **the box**, the arm64 Linux
machine where Frostline is installed and your devices run. Many people do not need it.

- [Do you need it?](#do-you-need-it)
- [What you need](#what-you-need)
- [Install it](#install-it)
- [Give your agents the tools](#give-your-agents-the-tools)
- [First look and tap](#first-look-and-tap)
- [What runs where](#what-runs-where)
- [How the laptop reaches the box](#how-the-laptop-reaches-the-box)
- [Your login](#your-login)
- [Updating](#updating)
- [Limits](#limits)

## Do you need it?

It depends on where your code and your agent are.

**Both on the box: no.** You `ssh` in, or your agent runs there. [Install Frostline on the box](install.md) and you are done.
This is the simplest way, and the one we recommend for agents.

**Your agent on the laptop, your app already on the box: no.** Run the agent's tools over `ssh`:

```sh
claude mcp add frostline -- ssh you@BOX frostline mcp
```

The agent gets `execute` and `search`. `ssh you@BOX` must work without a password prompt. You copy builds to the box yourself,
and the device cannot reach a Metro or a backend on the laptop.

**Your code, Metro or a backend on the laptop: yes.** This is what the client adds over `ssh`:

| | Over `ssh` | With the laptop client |
|---|---|---|
| **A new build** | you copy it, then add it on the box | `frostline app add` sends it, and only the files that changed |
| **Metro and backends on the laptop** | not reachable | `frostline rn up` and `frostline net forward 3000` carry them to the device |
| **Screenshots and results** | stay on the box | are saved on the laptop |
| **Agent tools** | `execute`, `search` | also `app`, `rn` and `net` |
| **Access** | a full shell on the box | no shell. A login ends after 30 days, can be revoked, and can be limited to one device |
| **What it costs** | nothing | a network route to the box, and one HTTPS service switched on there |

It is not faster: over the network, an empty agent call took 16 ms over `ssh` and 17 ms with the client (median of 10, kit 4.38.45, 2026-12-17, on one box, over the same
network). On the box itself one takes 6.5 ms ([numbers](numbers.md#agent-calls)).

There is no separate server to install. The service is part of the same Frostline install, and connecting switches it on.
If the box is a team's, read [one person or a team](team.md) too.

## What you need

- A box with Frostline installed ([install](install.md)): your own, or a team's, with an account for you.
- A macOS or Linux laptop (arm64 or x86_64).
- **Your own box:** `ssh you@BOX` works from the laptop. Nothing else: no tailnet, no port to open.
- **A team box:** a tailnet, VPN or private network between the laptop and the box ([routes](#how-the-laptop-reaches-the-box)).

## Install it

### Your own box: one line

On the laptop, as yourself, with `you@BOX` being what you already type to `ssh` into the box:

```sh
ssh you@BOX frostline connect you@BOX | sh
```

It installs `~/.local/bin/frostline` from the box and connects it to the box. The last lines say that it works and what to type
next. If `~/.local/bin` is not on your `PATH`, it prints the exact line to add to your shell's startup file; it does not edit
the file itself.

A host from `~/.ssh/config` works as typed, with its port, jump host and key. Without one, put `-p PORT`, `-J JUMP` or `-i KEY`
after `connect` too: `ssh -p 2222 you@BOX frostline connect -p 2222 you@BOX | sh`. Other ssh options go in `~/.ssh/config`.

The client reaches the box through ssh from then on: there is no tunnel to keep open and no port on the laptop. It keeps one ssh
connection for 5 minutes after the last command, and `frostline mcp` closes it when the agent's session ends. It opens the
connection again by itself, for example after the laptop slept. If your key has a passphrase and no ssh agent holds it, ssh
asks for it on the terminal.

To connect another box later, the client is already there: `frostline connect you@OTHER`.

#### What connect trusts

**The live ssh connection.** While that connection is open, any program that runs as your user on the laptop can use it to
run commands on the box as you. It needs no key or passphrase. This is the same as turning on ssh's own `ControlMaster`. The
laptop account is the boundary: don't connect from an account that runs programs you don't trust.

**Your box shell's output.** `| sh` runs everything the box sends on standard output, including anything your startup files
on the box (`~/.bashrc`, `~/.profile`) print before the script. Keep those files quiet on standard output, and never let them
print text that someone else controls.

**The sha256 check.** The script checks the client it downloads against a sha256 in the script. That proves the download
arrived whole, with no banner text mixed in. It does not prove the box is honest: the script and the client both come from the
box, and running the line already trusts that box account. The line also replaces any `~/.local/bin/frostline` you have, and
the client then takes its updates from that box. To connect more boxes without moving updates, run `frostline connect
you@OTHER` instead.

**Your known_hosts file.** ssh's own host-key check is what proves you reached your box. Running `frostline connect` again
accepts whatever key the box's service now shows, because ssh vouched for the box. Keep `StrictHostKeyChecking` on, and don't
answer yes to a changed host key you can't explain.

### A team box: an invite

**1. An admin makes an invite, on the box:** `sudo frostline team add NAME` for a new person, `sudo frostline team invite NAME`
for a new invite. Each prints one install line that starts with `curl` and ends with `| sh`. It works once, for 24 hours, and
is shown only now.

**2. Paste the line on the laptop**, as yourself, not as root. Copy all of it. **Do not remove the pin** (`--pinnedpubkey ...`):
without it, anyone on the network path can run code on your laptop.

It installs `~/.local/bin/frostline`, checks the download against the box's key, and logs you in. If it says
`not installed`, nothing was installed, and the line above it says why:

| `curl` says | Why |
|---|---|
| `Failed to connect` | the laptop does not reach the box: check the VPN or tailnet |
| `401` | the invite is used or expired: ask for a new one |
| `login failed`, and `the invite is still unused` | the box was busy: paste the same line again |
| a `pinned public key` error | the line is wrong, or this is not your box: ask for a new one |

To withdraw an unused invite: `sudo frostline team invite --revoke ID NAME`. The box prints the ID with the invite.

## Give your agents the tools

```sh
frostline mcp install --device NAME
```

This adds the `frostline` MCP server to Claude Code, Codex and Cursor, whichever are on the laptop, and the agent skill to
Claude Code and Codex. Restart the agent. `--dry-run` shows the change and writes nothing; `--client claude` picks one agent.

With `--device NAME`, the agent and you use the same device, so you can both look at its screen. Without it, each agent
connection gets a device of its own.

On a laptop the server has three more tools beside `execute` and `search`, and they run on the laptop: `app` uploads a build,
`rn` runs [React Native](react-native.md) against your local Metro, and `net` carries a local backend to the device. They read
files only in the folder the agent was started in; `--folder DIR` at install opens another. More about agents:
[agents.md](agents.md).

## First look and tap

```sh
frostline up settings                                # no build needed
frostline tap "General" --expect-visible "About"
frostline look --out home.png                        # the picture is saved on the laptop
frostline down
```

Your own app, built for the arm64 simulator, is uploaded from the laptop:

```sh
frostline app add MyApp.app
frostline up MyApp
```

An app folder that is sent this way has the date of its upload on every file. If your app shows its build date or goes by the
dates of its files, send an archive, which keeps them:

```sh
tar czf MyApp.tar.gz MyApp.app
frostline app add MyApp.tar.gz
```

## What runs where

- **On the box:** the devices, your apps and their data.
- **On the laptop:** the command itself, your agent, Metro and your backends. `frostline net forward 3000` lets the device
  reach port 3000 of the laptop, and `frostline net forward 3000 --end` ends it.
- **Only on the box:** some commands, such as `run`, `setup`, `serve`, `team` and `token`. The client refuses them, says why,
  and prints the `ssh` form. `frostline help` lists what runs from the laptop.

The client can know several boxes. `frostline context ls` lists them, `frostline context use NAME` chooses one, and
`frostline --context NAME up MyApp` uses one for a single command.

## How the laptop reaches the box

The client trusts only the box's own key, so a proxy that opens TLS in the middle cannot work.

- **ssh (your own box).** `frostline connect` carries the client's connection inside ssh (`ssh -W`), so ssh's login is the only
  thing the laptop needs. TLS with the box's key runs inside it as on any other route.
- **Tailnet (a team box).** Nothing to set up: the invite names the box's tailnet address.
- **VPN or private network (team boxes).** An admin names one address of the box, restarts each member's service and makes new
  invites. Open TCP 7401-7499 to your laptops only.

  ```sh
  echo 192.168.1.20 | sudo tee /etc/frostline/serve-listen    # loopback, private, link-local or tailnet only
  sudo systemctl --machine=NAME@.host --user restart frostline-serve.service
  sudo frostline team invite NAME
  ```

  If a member's service does not come back, fix or remove the file, then:
  `sudo systemctl --machine=NAME@.host --user reset-failed frostline-serve.service && sudo systemctl --machine=NAME@.host --user restart frostline-serve.service`.
- **The public internet is not supported.** Do not give the service a public address, forward a public port to it, or publish it
  through a public tunnel.

How the service works, and its security rules: [SERVE.md](../canon/remote/SERVE.md).

## Your login

A login lasts 30 days. On your own box, run `frostline connect you@BOX` again: within 7 days of the end it makes a new login
and ends the old one; before that it only says you are connected. On a team box, ask for a new invite. The login can drive your
devices, add apps and carry forwards. It cannot administer the box.

On the box, `frostline token ls` lists logins and `frostline token revoke NAME` ends one, with its open sessions. To switch the
service off on your own box:

```sh
systemctl --user disable --now frostline-serve.service frostline-forward-broker.socket frostline-mcp-broker.socket
```

That does not end logins: revoke them too.

**To undo a connect**, on the laptop: `frostline context rm BOX` ends that login on the box too, and closes the ssh connection.
If it cannot reach the box, or your key needs a terminal, it says the box's token is still valid, until when, and prints the
exact `ssh ... frostline token revoke NAME` line to run later. Then `rm ~/.local/bin/frostline` if no other box uses it.

**A login for one device only**, for example for an agent, on a box the laptop reaches by tailnet, VPN or private network (not
yet through `connect`). Make a token on the box (it is printed once; save it in a file on the
laptop), then log in under another name, or it replaces your own login:

```sh
frostline token create --name N --scope drive --device D                                          # on the box
frostline context ls --json                                                                       # on the laptop: the url and the pin
frostline login URL --pin PIN --name BOX-agent --default-device D --token-file FILE
frostline context use BOX-agent                                                                  # use this login from now on
```

## Updating

The client comes from your box, and follows it. When the box gets a new kit, the next command that needs it updates the client,
says so, and runs your command again. Only the box you installed from does this on its own.

```sh
frostline update                 # take the box's build now
frostline update --rollback      # put the previous one back; it then stops updating itself until you run update
```

On the box, `frostline update` is another thing: it moves the box to the newest release, or to
[a kit you name](../canon/docs/ALPHA-UPDATE.md) with `--from`.

## Limits

- An Intel Mac has a build, but the install line has not been run on one.
- The macOS program is not notarized. Install it with the line, not from a copy a browser downloaded.
- Freezing and stepping frames from a laptop needs an admin token.
- More: [known issues, "Laptop login"](../canon/docs/ALPHA-KNOWN-ISSUES.md#laptop-login).
