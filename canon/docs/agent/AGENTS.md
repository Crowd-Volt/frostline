# Frostline (iOS simulator on this Linux box)

This project runs its iOS simulator builds with `frostline`. Before driving it, load the skill:

- Path: `frostline skill` prints it (installed kit: `/opt/frostline/docs/agent/SKILL.md`).
- Claude Code: `frostline skill --install` copies it to `~/.claude/skills/frostline/SKILL.md`.
- Other agents: read that file before your first `frostline` call.

## The first hour

```sh
frostline doctor --host --json            # install check; fix what `next` says
frostline add MyApp.app                   # once per build
frostline up MyApp --minutes 60 --json    # launch; returns at "state": "ready"
frostline ui-tree --compact --json        # what is on screen, as text; prefer this to screenshots
frostline tap-label "Sign in" --wait 5 --expect-visible "Welcome"   # act and check in one call (exit 16 if it did not happen)
frostline type "hello"                    # type into the focused field; secrets: type --secret < FILE
frostline wait-for "Loading" --gone --timeout 20   # wait on a condition
frostline record /tmp/take --seconds 5 --video     # a clip as evidence
frostline down                            # end the session when you are done
```

## Rules

- Piped output is one JSON object. Check `ok`; when an error has `next`, run it.
- Never `sleep` and never loop around `ui-tree`: `wait-for`, `find --wait`, `tap-label --wait`, `wait-stable`.
- Check a step with `--expect-*` on the action or `frostline expect` after it, not by reading a screenshot.
- `frostline help --json` lists every verb, option and example; `frostline help time` explains durations.
- Never put secrets in argv or in your output; use `--secret` / `--secrets FILE`.
- Write recordings and reports under `/tmp` (`record /tmp/take`, `report --out /tmp`).
- Bugs: `frostline doctor`, then `frostline report --out /tmp`, and give the user the bundle path.
- Known failures and limits: `/opt/frostline/docs/ALPHA-KNOWN-ISSUES.md`.
