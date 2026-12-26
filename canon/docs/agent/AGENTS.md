# Frostline (iOS simulator on this Linux box)

This project runs its iOS simulator builds with `frostline`. Before driving it, load the skill:

- Path: `frostline mcp skill --print` prints it (installed kit: `/opt/frostline/docs/agent/SKILL.md`).
- Claude Code: `frostline mcp skill --install` copies it to `~/.claude/skills/frostline/SKILL.md`.
- MCP: the frostline server serves the current text as resource `skill://frostline/SKILL.md`.
- Other agents: read that file before your first `frostline` call.

## The first hour

```sh
frostline doctor --json            # install check; fix what `next` says
frostline app add MyApp.app                   # once per build
frostline up MyApp --minutes 60           # launch; returns at "state": "ready", with the commands that look at it and end it
frostline look --json                     # the screen in one call: labels, roles, frames, verdict (--image: picture)
frostline tap "Sign in" --wait 5 --expect-visible "Welcome"   # act and check in one call (exit 16 if it did not happen)
frostline type "hello"                    # type into the focused field; secrets: type --secret < FILE
frostline wait "Loading" --gone --timeout 20   # wait on a condition
frostline record /tmp/take --seconds 5 --video --min-frames 1   # a clip as evidence (also of a still screen)
frostline down --wait                     # end the device you started, and proof that nothing of it is left
```

For a React Native or Expo development build, run `frostline rn up MyApp --port 8081 --wait-for Home` on the machine running Metro; it returns once the app is ready and `frostline rn down` ends it (`--forward PORT` for a local backend). Use your own ready label.

## Rules

- Piped output is one JSON object. Check `ok`; `next` is one whole command: run it. `or` has others, `hint` the words, sometimes alone.
- Never `sleep` and never loop around `look`, `status` or `pgrep`: `wait LABEL`, `tap LABEL --wait`,
  `wait --still`, and `frostline wait --for ready|device-gone|cache-ready|background-idle|quiet [--hold S]|run-done NAME|file PATH`.
- Do not read files under the state folder: `frostline run show`, `frostline logs --run last`, `frostline device list`, `frostline frame stats`.
- Check a step with `--expect-*` on the action or `frostline expect` after it, not by reading a screenshot.
- Add `--strict` when a tap must have an effect (exit 18 `no-effect` otherwise). On a screen that never stops moving
  (map, video, game) use `wait --still --ms 500 --or-after 5` and read `still`.
- `frostline help --json` lists every verb, option and example; `frostline help time` explains durations.
- Never put secrets in argv or in your output; use `--secret` / `--secrets FILE`.
- Write recordings and reports under `/tmp` (`record /tmp/take`, `report --out /tmp`).
- Bugs: `frostline autopsy` and `frostline doctor`, then `frostline report --out /tmp`, and give the user the bundle path.
- On a laptop login, `run`, `gc`, `artifacts`, `setup`, `serve`, `team`, `token` and `device trust|untrust` are box-only: use MCP `execute` or ssh.
- Known failures and limits: `/opt/frostline/docs/ALPHA-KNOWN-ISSUES.md`.
