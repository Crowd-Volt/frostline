# Frostline (iOS simulator on this Linux box)

This project runs its iOS simulator builds with `frostline`. Before driving it, load the skill:

- Path: `frostline skill` prints it (installed kit: `/opt/frostline/docs/agent/SKILL.md`).
- Claude Code: `frostline skill --install` copies it to `~/.claude/skills/frostline/SKILL.md`.
- Other agents: read that file before your first `frostline` call.

## The 5 commands you will use most

```sh
frostline up MyApp --json                 # launch (add it first: frostline add MyApp.app); wait for "state": "ready"
frostline ui-tree --compact --json        # what is on screen, as text; prefer this to screenshots
frostline tap-label "Sign in" --wait 5    # tap by label (tap X Y for a point from ui-tree "c")
frostline type "hello"                    # type into the focused field; secrets: type --secret < FILE
frostline down                            # end the session when you are done
```

## Rules

- Piped output is one JSON object. Check `ok`; when an error has `next`, run it.
- Never put secrets in argv or in your output; use `--secret` / `--secrets FILE`.
- Write recordings and reports under `/tmp` (`record /tmp/take`, `report --out /tmp`).
- Bugs: `frostline doctor`, then `frostline report --out /tmp`, and give the user the bundle path.
- Known failures and limits: `/opt/frostline/docs/ALPHA-KNOWN-ISSUES.md`.
