"""Regenerate the command reference in the shipped Frostline skill."""

import argparse
import json
import re
from pathlib import Path

from frostline_commands.reference import write_skill
from frostline_commands.registry import COMMANDS
from frostline_commands.schema import code_mode_contracts


def render_manifest(template: str) -> str:
    verb_sources = Path(__file__).resolve().parent / "verbs"
    verbs = {}
    for path in sorted(verb_sources.glob("*.json")):
        if path.stem in ("root", "env_keep"):
            continue
        source = json.loads(path.read_text(encoding="utf-8"))
        name = source["name"]
        if name != path.stem:
            raise ValueError(f"Verb name {name!r} does not match {path.name}")
        verbs[name] = source["manifest"]

    # Keep the migration export in sync with the still-live legacy registry.
    for command in COMMANDS:
        for name, entry in command.manifest_verbs.items():
            if verbs.get(name) != entry:
                raise ValueError(f"Legacy registry differs from verbs/{name}.json")

    sections = {
        "route": {
            key: value
            for command in COMMANDS
            for key, value in command.manifest_routes.items()
        },
        "verb": verbs,
        "call": code_mode_contracts(COMMANDS),
    }
    seen: set[tuple[str, str]] = set()

    def expand(match: re.Match[str]) -> str:
        section, key = match.groups()
        seen.add((section, key))
        value = sections[section][key]
        if section == "call":
            body = json.dumps(value, ensure_ascii=False, indent=2)
            arguments = value["args"]
            if isinstance(arguments, list) and len(arguments) < 2:
                # The legacy call table puts short argument variants on one line.
                args = json.dumps(arguments, ensure_ascii=False)
                body = re.sub(
                    r'("args": )\[.*?\n  \]', lambda m: m[1] + args, body, flags=re.S
                )
            return f'      "{key}": ' + body.replace("\n", "\n      ")
        indent = "      " if section == "route" else "    "
        return f'{indent}"{key}": ' + json.dumps(value, ensure_ascii=False)

    result = re.sub(
        r'(?m)^ +"[a-z_ -]+": "@@(route|verb|call):([a-z_ -]+)@@"', expand, template
    )
    expected = {(section, key) for section, items in sections.items() for key in items}
    if seen != expected:
        raise ValueError(
            f"Missing registry entries in verbs.template.json: {sorted(expected - seen)}"
        )
    manifest = json.loads(result)
    exposures = {
        verb: method["exposure"]
        for method in manifest["code_mode"]["surface"]["methods"].values()
        for verb in method.get("cli_verbs", ())
    }

    def expose(match: re.Match[str]) -> str:
        verb = match[1]
        return f'{match[0][:-1]}, "exposure": "{exposures.get(verb, "cli-only")}"' + "}"

    header, verbs = result.split('  "verbs": {\n', 1)
    return (
        header
        + '  "verbs": {\n'
        + re.sub(r'(?m)^    "([^"\n]+)": \{.*\}(?=,?$)', expose, verbs)
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    tools = Path(__file__).resolve().parent
    manifest = tools / "verbs.json"
    generated = render_manifest(
        (tools / "verbs.template.json").read_text(encoding="utf-8")
    )
    if args.check and manifest.read_text(encoding="utf-8") != generated:
        print(
            "Frostline verbs.json is stale. Run canon/stack/tools/generate_cli_reference.py."
        )
        return 1
    if not args.check:
        manifest.write_text(generated, encoding="utf-8")
    skill = Path(__file__).resolve().parents[2] / "docs/agent/SKILL.md"
    examples = tuple(
        command for command in COMMANDS if command.name in ("status", "tap", "up")
    )
    if write_skill(skill, examples, check=args.check):
        return 0
    print(
        "Frostline skill reference is stale. Run canon/stack/tools/generate_cli_reference.py."
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
