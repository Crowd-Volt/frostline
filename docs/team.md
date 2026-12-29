# One person or a team

Frostline has two modes. Choose by who uses the box, the arm64 Linux machine that Frostline runs on.

- [Which one do I need?](#which-one-do-i-need)
- [Make a team box](#make-a-team-box)
- [Add people](#add-people)
- [Set limits](#set-limits)
- [Remove a person](#remove-a-person)
- [What is shared and what is not](#what-is-shared-and-what-is-not)
- [Isolation: add only people you trust](#isolation-add-only-people-you-trust)
- [Updates](#updates)

## Which one do I need?

| | One person (the default) | A team |
|---|---|---|
| **Who uses the box** | one account | several accounts, each a person or an agent with its own Linux account |
| **Install** | the [install](install.md#install-on-the-box-everyone) | the same, with `--team` |
| **Connect a laptop** | `ssh you@BOX frostline connect you@BOX \| sh`, on the laptop | an admin runs `sudo frostline team add NAME`, also for themselves |
| **Routes to the box** | ssh | a tailnet, a VPN or private network |
| **Devices at once** | what CPU and memory hold | also a count: 6 for each person and 24 for the box, unless you change it |
| **A started device kept waiting**, for faster launches | one, on a box with 12 GiB of memory or more | off until an admin turns it on |

If more than one person uses the box, use team mode. One person with several laptops or agents does not need it.
An unprivileged container (Incus, LXD) whose store is on its own disk takes one account only, so no team:
[DEV-BOX.md](../canon/docs/DEV-BOX.md), "A container".

## Make a team box

Use the line from the [install page](install.md#install-on-the-box-everyone), and end it with `bash -s -- --team` instead of
`bash`:

```sh
curl -fsSL .../get.sh | bash -s -- --team      # the whole address is on the install page
```

Your account becomes the first administrator. If Frostline is already installed for one person, run the same line: your apps and
saved data stay. If you had connected a laptop before, connect it again, because your service moves to another port:

```sh
systemctl --user restart frostline-serve.service
sudo frostline team invite YOU           # then paste the new line on the laptop
```

## Add people

Each person needs a Linux account on the box first. `frostline team add` makes their place and prints one install line. Send it
to them privately: it works once, for 24 hours.

```sh
sudo adduser ana
sudo frostline team add ana
```

Ana pastes the line on a Mac or Linux laptop, and it is connected: [the laptop client](laptop.md). Or Ana uses the box over
`ssh` and runs `frostline` there. Both ways reach the same devices.

A box with no tailnet needs `--host` on `team add` and `team invite`:
[how the laptop reaches the box](laptop.md#how-the-laptop-reaches-the-box).

| Task | On the box |
|---|---|
| A new invite, for another laptop or when a login ends after 30 days | `sudo frostline team invite NAME` |
| Withdraw an invite that was not used | `sudo frostline team invite --revoke ID NAME`, or `--revoke all` for every one of NAME's |
| List the people, or who runs which device | `sudo frostline team ls`, `sudo frostline team ls --devices` |
| Let somebody see those lists | `sudo frostline team set NAME --admin` |

All changes to a team need `sudo`. Being an admin of the team only lets a person read the lists.

## Set limits

```sh
sudo frostline team set ana --slots 4    # devices ana may run at once (6 to begin with)
sudo frostline team box --slots 16       # devices on the whole box (24 to begin with)
```

Past a limit, `frostline up` says which limit it met. Each person is also kept a share of the box's memory, in
proportion to their device limit. Memory that nobody uses is lent to whoever needs it, and taken back when its owner returns.

## Remove a person

```sh
sudo frostline team remove ana           # add --force if ana's devices are running: it ends them
```

This ends everything that Ana runs on the box, not only the devices (it says how many processes that is before it does it), ends
Ana's access to devices, withdraws the invites that Ana has not used, and stops Ana's logins from working. When Ana's service is not running,
the invites are withdrawn when you add Ana again, and the command says so. Ana's Linux account, home folder, apps and data stay, until you
delete the account. If you add Ana to the team again, logins that have not expired work again, and the device limit is back at 6.

## What is shared and what is not

| Each person has their own | Everybody shares |
|---|---|
| devices, and their screens | the CPU, memory, disk and network |
| apps, and the apps' saved data | the installed Frostline release |
| run records, snapshots and recordings | one copy of Apple's iOS runtime, read-only |
| logins, and the service their laptop talks to | the box's `127.0.0.1` |

There is no shared app list: each person adds the app themselves.

## Isolation: add only people you trust

Frostline separates people the way Linux separates accounts on a shared server. One person cannot drive, stop or read another's
devices, apps, data or recordings.

It is not a wall between people who do not trust each other:

- It does not protect against somebody with root, or with a hole in the Linux kernel.
- A server that one person starts on the box's `127.0.0.1`, such as Metro, can be read by everybody on the box. Run it on your
  laptop instead: [React Native](react-native.md).
- People can see some facts about each other, such as who is logged in.
- It is not a sandbox for apps. Run only apps you trust, and keep secrets off the box.

Add only people to whom you would give a shell on the box. Give the others a box of their own. The full list, with what was
measured: [SECURITY.md](../SECURITY.md#team-boxes-what-members-can-see-of-each-other-01).

## Updates

One update changes the release for everybody. It refuses while anybody's device is up, and names the devices:
[updates and rollback](../canon/docs/ALPHA-UPDATE.md). Laptops then update themselves:
[the laptop client](laptop.md#updating).

How it works inside: [the arbiter](../canon/docs/ARBITER.md).
