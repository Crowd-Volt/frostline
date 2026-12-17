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

It is not faster: an empty agent call took 16 ms over `ssh` and 17 ms with the client (measured on one box, over the same
network).

**Setting the client up without a tailnet is clumsy today:** it takes an ssh tunnel that stays open in its own terminal. A
one-line setup over ssh is planned. Until then, use one of the first two ways if you can, or put both machines on a tailnet.

There is no separate server to install. The service is part of the same Frostline install, and making an invite switches it on.
If the box is a team's, read [one person or a team](team.md) too.

## What you need

- A box with Frostline installed ([install](install.md)): your own, or a team's, with an account for you.
- A macOS or Linux laptop (arm64 or x86_64) with `curl`.
- **Both machines on one tailnet** ([Tailscale](https://tailscale.com)). This is the way to use today. Without one, see
  [the other routes](#how-the-laptop-reaches-the-box) before you start: their steps are different.

## Install it

**1. Make an invite, on the box.**

| Whose box | Run on the box |
|---|---|
| Your own | `frostline serve invite`, from your own shell, without `sudo` |
| A team box, a new person | `sudo frostline team add NAME` (an admin; the account must exist) |
| A team box, a new invite | `sudo frostline team invite NAME` (an admin) |

Each prints one install line that starts with `curl` and ends with `| sh`. It works once, for 24 hours, and is shown only now.
Making an invite also switches on the box's HTTPS service for that account, and it stays on. If the box has no tailnet, the
command stops and says so: go to [the other routes](#how-the-laptop-reaches-the-box).

**2. Paste the line on the laptop**, as yourself, not as root. Copy all of it. **Do not remove the pin** (`--pinnedpubkey ...`):
without it, anyone on the network path can run code on your laptop.

It installs `~/.local/bin/frostline`, checks the download against the box's key, and logs you in. There is no separate
login step. If it notes that `~/.local/bin` is not on your `PATH`, add the line it shows. If it says `not installed`, nothing
was installed, and the line above it says why:

| `curl` says | Why |
|---|---|
| `Failed to connect` | the laptop does not reach the box: check the VPN or tailnet |
| `401` | the invite is used or expired: ask for a new one |
| `login failed`, and `the invite is still unused` | the box was busy: paste the same line again |
| a `pinned public key` error | the line is wrong, or this is not your box: ask for a new one |

To withdraw an unused invite, run `frostline serve invite --revoke ID` (on a team box,
`sudo frostline team invite --revoke ID NAME`). The box prints the ID with the invite.

## Give your agents the tools

```sh
frostline mcp install --device NAME
```

This adds the `frostline` MCP server to Claude Code, Codex and Cursor, whichever are on the laptop, and the agent skill to
Claude Code. Restart the agent. `--dry-run` shows the change and writes nothing; `--client claude` picks one agent.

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

- **Tailnet.** Nothing to set up: the invite names the box's tailnet address.
- **VPN or private network (team boxes).** An admin names one address of the box, restarts each member's service and makes new
  invites. Open TCP 7401-7499 to your laptops only.

  ```sh
  echo 192.168.1.20 | sudo tee /etc/frostline/serve-listen    # loopback, private, link-local or tailnet only
  sudo systemctl --machine=NAME@.host --user restart frostline-serve.service
  sudo frostline team invite NAME
  ```

  If a member's service does not come back, fix or remove the file, then:
  `sudo systemctl --machine=NAME@.host --user reset-failed frostline-serve.service && sudo systemctl --machine=NAME@.host --user restart frostline-serve.service`.
- **An ssh tunnel.** It needs no tailnet, but more steps: [below](#with-an-ssh-tunnel).
- **The public internet is not supported.** Do not give the service a public address, forward a public port to it, or publish it
  through a public tunnel.

How the service works, and its security rules: [SERVE.md](../canon/remote/SERVE.md).

### With an ssh tunnel

You need two terminals on the laptop. `you@BOX` below is what you already type to `ssh` into the box. The steps use port 7400,
the usual one for your own box. If step 1 prints another port, use that one in step 2.

1. **Terminal 1: make the invite on the box.**

   ```sh
   ssh you@BOX
   frostline serve invite --host 127.0.0.1             # your own box
   ```

   On a team box, an admin runs `sudo frostline team invite NAME --host 127.0.0.1` and sends you the line.

   You see `serve on port 7400`, a reminder to keep a tunnel running, and one long line that starts with `curl` and ends with
   `| sh`. Copy the whole `curl` line. It works once, for 24 hours. Then type `exit`: terminal 1 is on the laptop again.

2. **Terminal 2: open the tunnel, on the laptop.**

   ```sh
   ssh -N -L 7400:127.0.0.1:7400 you@BOX
   ```

   It prints nothing and does not come back to the prompt. That is right. **Leave this terminal open**, now and whenever you
   use the client.

3. **Terminal 1: paste the `curl` line, on the laptop.** You see `Logged in to 127.0.0.1`, then
   where the client was installed.

4. **Terminal 1: check it.**

   ```sh
   frostline up settings
   ```

   You see `Settings is on screen`; the first launch on a box can take two minutes. `frostline down` stops it.

If the tunnel closes, for example when the laptop sleeps, `frostline` commands on the laptop stop with
`Cannot reach the box at 127.0.0.1:7400`. Run the line from step 2 again. You do not need a new invite.

If `ssh` says `Address already in use`, the port is taken on the laptop. Choose another, for example
`ssh -N -L 7500:127.0.0.1:7400 you@BOX`, and change the port in the `curl` line's `https://127.0.0.1:7400` to match.

## Your login

A login lasts 30 days. After that the box refuses it: ask for a new invite and run the new line. The login can drive your
devices, add apps and carry forwards. It cannot administer the box.

On the box, `frostline token ls` lists logins and `frostline token revoke NAME` ends one, with its open sessions. To switch the
service off on your own box:

```sh
systemctl --user disable --now frostline-serve.service frostline-forward-broker.socket frostline-mcp-broker.socket
```

That does not end logins: revoke them too.

**A login for one device only**, for example for an agent. Make a token on the box (it is printed once; save it in a file on the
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

On the box, `frostline update` is another thing: it [changes the kit](../canon/docs/ALPHA-UPDATE.md).

## Limits

- An Intel Mac has a build, but the install line has not been run on one.
- The macOS program is not notarized. Install it with the line, not from a copy a browser downloaded.
- Freezing and stepping frames from a laptop needs an admin token.
- More: [known issues, "Laptop login"](../canon/docs/ALPHA-KNOWN-ISSUES.md#laptop-login).
