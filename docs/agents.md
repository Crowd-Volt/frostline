# Agents

Frostline gives an agent its own iOS device and one MCP server to drive it. The agent writes a short script of typed
`d.*` calls, and every call can check its own result.

- [Connect your agent](#connect-your-agent)
- [What the agent gets](#what-the-agent-gets)
- [A first script](#a-first-script)
- [Devices and sessions](#devices-and-sessions)
- [The skill](#the-skill)
- [From a shell or CI](#from-a-shell-or-ci)
- [Reference](#reference)

## Connect your agent

**Not installed yet?** Give your agent one link and it installs Frostline, connects the MCP server and drives
the sample app: paste `Install this:` and the raw link of [SKILL.md](../SKILL.md) (the README's Quickstart has the line).

**On the box** (the agent runs on the same machine as Frostline):

```sh
frostline mcp install                     # Claude Code, Codex and Cursor: every one this machine has
frostline mcp install --client claude     # or just one; --dry-run shows the change first
```

Restart the agent afterwards. To check the server without an agent, run one script through it:

```sh
frostline mcp call execute '{"script": "d.up({app: \"settings\"}); console.log(d.look().labels?.length)"}'
```

By hand, the same entry is:

| Agent | Command or config |
|---|---|
| Claude Code | `claude mcp add frostline -- frostline mcp` |
| Codex | `codex mcp add frostline -- frostline mcp` |
| Cursor | in `~/.cursor/mcp.json`: `{"mcpServers": {"frostline": {"command": "frostline", "args": ["mcp"]}}}` |

**From another machine over ssh** (the session runs as your account on the box):

```sh
claude mcp add frostline -- ssh you@BOX frostline mcp
```

That needs nothing on your machine but `ssh`, and no password prompt. The agent uses apps that are already on the box.

**From a laptop, with your own builds, Metro or backends:** install the [Frostline laptop client](laptop.md), then run `frostline mcp install --device NAME`
on the laptop. The agent can then also use Metro and backends that run on the laptop ([React Native](react-native.md)).

## What the agent gets

Two tools, not one per command:

- `execute` runs a JavaScript or TypeScript script against the agent's device. `d.*` calls are synchronous.
- `search` finds operations and their TypeScript types. The resource `frostline://run/fl.d.ts` lists them all.

An `execute` call takes 6.5 ms for a script the session already ran, and a verified tap 291 ms
([numbers](numbers.md#agent-calls)), so a script can check after every step without slowing the agent down.

## A first script

```ts
d.up({app: "settings"});
d.tap("General", {expect: {visible: "About"}});     // tap, and fail unless "About" shows up
console.log(d.look().labels?.map((l) => l.label)); // what is on screen
```

Each connection starts with an empty device, so a script starts with `d.up`. If a device you started from your shell
is still up, `d.up` answers `busy`: see [Devices and sessions](#devices-and-sessions).

A run attaches its first three pictures to the answer. Every picture is also a file: `image_path` in the look's reply,
`image_paths` in the run's.

A call that fails throws a `FrostlineError` with a `code` (`not-found`, `expectation`, `scope` and so on) and a
`message` that says what was on screen. The script can catch the ones it can act on.

The answer of a run that failed begins with the step: its number, its line in the script, what was expected and what the
screen says. If an app from Metro had a JavaScript error, `js_error` stands beside it, with the file and
the line where the packager or the app names them. An error that need not be why the step failed is `unsure_js_error`, and
its `why_unsure` says why: several phones show the project from one Metro and the error may be another phone's, it was there
before the script began and no page of it covers the app, or it is one of the project's web page, Android app or server.

## Devices and sessions

- Each MCP connection gets its own device. It goes down 120 s after the agent disconnects (`--grace` changes that),
  and so does the app data its runs made. Snapshots it saved stay.
- A device that is up keeps the build it runs. After the `app` tool added a new one, a script says `d.down()`, then
  `d.up`. A `d.up` alone answers `already: true`, with `build.same: false` while the device runs an older build.
- `frostline mcp --device NAME` sends every call that names no device to `NAME`, so you and the agent can look at the
  same screen.
- On your own box, a device you start from your shell without `--device` holds the whole box. End it
  (`frostline down`) before an agent starts its own, or start yours with `--device NAME`. An `up` beside it is refused and
  says whose phone has the machine and until when; `frostline up MyApp --queue 600` waits in line and starts by itself when
  that phone ends. The line orders those who wait in it: an `up --device NAME` without `--queue` can start before them.
  `frostline status` says `free: true` or `false`.
- On the box, the agent's own shell belongs to its session: a command there that names no device goes to the session's
  device, and a device the shell starts is one its scripts can drive too. While an agent is connected, such a device
  belongs to its session, and scripts of other sessions no longer drive it; your own typed command still does. One it starts
  without a name is the session's own: it goes down, with its app data, after the agent does, and the answer of that `up`
  says so (`ends_with_session`). One it starts with `--device NAME` stays up. Frostline tells the shell by its process, so
  your own terminal is never taken for the agent's, and nobody else's device becomes the agent's.

## The skill

The skill is a short guide that tells an agent how to use Frostline well: wait on conditions instead of sleeping,
check each step, read failures. `frostline mcp install` puts it in Claude Code's and Codex's skills. For another agent:
`frostline mcp skill --install --dir DIR`, or `frostline mcp skill --print`. The MCP server also serves it as the
resource `skill://frostline/SKILL.md`. The text: [SKILL.md](../canon/docs/agent/SKILL.md); a short version for an
`AGENTS.md`: [AGENTS.md](../canon/docs/agent/AGENTS.md).

## From a shell or CI

The same script runs without an agent:

```sh
frostline run first.ts          # the script above, saved as first.ts
```

Every command prints one JSON object when its output is piped (check `ok`; when there is a `next`, run it: it is one whole command; `or` lists other commands that are a way on too, and `hint` says the rest in words, sometimes alone). `next_options` is what 0.2.0 called `or`; the few refusals that had it keep it beside `or` in this release, and the next release has it no more. A step whose `hint` says that a person decides, or to ask a person, is for them: do not run it unasked. `frostline help --json` describes every verb, option, exit code and example.

When an agent with a Frostline MCP server types `frostline up`, `rn up`, `status`, `down` or `autopsy` in its shell, a good
answer is short: the app, the device (or what ended the app) and the commands that go on and print the rest. With `--json` or `--verbose`
it has every field, as it always has for you, for CI and for every script, also one the agent runs.

## Reference

- [SKILL.md](../canon/docs/agent/SKILL.md): the agent skill
- [The laptop client](laptop.md) and [React Native](react-native.md)
- [TESTING.md](../canon/docs/TESTING.md): XCTest, XCUITest and flows
- `frostline mcp --help`, `frostline help --json`
