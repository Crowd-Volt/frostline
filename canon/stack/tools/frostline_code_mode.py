"""Typed device catalog shared by discovery, declarations and the run broker."""

import functools
import json
import math
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import frostline_config as FC

MANIFEST = Path(__file__).with_name("verbs.json")
DEFAULT_LIMIT = 20
MAX_LIMIT = 50


@functools.lru_cache(maxsize=1)
def surface() -> dict[str, Any]:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))["code_mode"]["surface"]


def methods() -> dict[str, Any]:
    return surface()["methods"]


@functools.lru_cache(maxsize=1)
def kit_capabilities() -> tuple[str, ...]:
    return FC.core_capabilities()


def documented_methods(
    catalog: dict[str, Any], capabilities: tuple[str, ...]
) -> dict[str, Any]:
    return {
        path: method
        for path, method in catalog["methods"].items()
        if "capability" not in method or method["capability"] in capabilities
    }


def typescript(shape: object) -> str:
    if isinstance(shape, list):
        return " | ".join(map(typescript, shape))
    if isinstance(shape, dict):
        return (
            "{ "
            + "; ".join(f"{key}: {typescript(value)}" for key, value in shape.items())
            + " }"
            if shape
            else "Record<string, never>"
        )
    assert isinstance(shape, str)
    return "number" if shape == "integer" else shape


def declaration(path: str, method: dict[str, Any], *, prefix: str = "d.") -> str:
    args = method["args"]
    params = ""
    if leading := method.get("leading"):
        options = {key: value for key, value in args.items() if key != leading}
        params = (
            f"{leading}: {typescript(args[leading])}, options?: {typescript(options)}"
        )
    elif args:
        optional = "?" if method.get("optional") else ""
        params = f"options{optional}: {typescript(args)}"
    return f"{prefix}{path}({params}): {method['reply']} | {method['failure']}"


def description(path: str, method: dict[str, Any]) -> str:
    lines = [method["description"]]
    for options in method.get("examples", ()):
        argument = json.dumps(options, ensure_ascii=False) if options else ""
        lines.append(f"Example: d.{path}({argument})")
    return "\n".join(lines)


def entries() -> tuple[dict[str, str], ...]:
    return _entries(kit_capabilities())


@functools.lru_cache(maxsize=2)
def _entries(capabilities: tuple[str, ...]) -> tuple[dict[str, str], ...]:
    return tuple(
        {
            "path": f"d.{path}",
            "description": description(path, method),
            "signature": declaration(path, method),
            **({"group": method["group"]} if "group" in method else {}),
        }
        for path, method in documented_methods(surface(), capabilities).items()
    )


def execute_description() -> str:
    available = entries()
    lines = [
        "Run a contained JavaScript or TypeScript check. Device calls finish synchronously.",
        surface()["saved_check_lifecycle"],
        "Core device methods:",
        *(entry["signature"] for entry in available if entry["path"].count(".") == 1),
        'Use search({namespace}) or search("query") in the script or call the MCP search tool:',
    ]
    for namespace, description in surface()["namespaces"].items():
        count = sum(entry["path"].startswith(f"d.{namespace}.") for entry in available)
        lines.append(f"d.{namespace} ({count}) · {description}")
    advanced = [
        entry["path"] for entry in available if entry.get("group") == "advanced"
    ]
    if advanced:
        lines.append("Advanced device methods: " + ", ".join(advanced))
    return "\n".join(lines)


def search(
    args: object, *, extensions: Iterable[Mapping[str, Any]] = ()
) -> dict[str, Any]:
    if isinstance(args, str):
        args = {"query": args}
    if not isinstance(args, dict) or args.keys() - {
        "query",
        "namespace",
        "limit",
        "offset",
    }:
        raise ValueError(
            "search takes a query string or query, namespace, limit and offset options"
        )
    query = args.get("query", "")
    if not isinstance(query, str) or len(query) > 120:
        raise ValueError("query must be a string up to 120 characters")
    namespace = args.get("namespace")
    if "namespace" in args and (
        not isinstance(namespace, str) or namespace not in surface()["namespaces"]
    ):
        raise ValueError("namespace must be " + ", ".join(surface()["namespaces"]))
    limit, offset = args.get("limit", DEFAULT_LIMIT), args.get("offset", 0)
    if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
        raise ValueError(f"limit must be an integer from 1 to {MAX_LIMIT}")
    if type(offset) is not int or offset < 0:
        raise ValueError("offset must be a non-negative integer")
    tokens = query.casefold().split()
    found = []
    for entry in entries():
        if namespace and not entry["path"].startswith(f"d.{namespace}."):
            continue
        words = (
            entry["path"] + " " + entry["description"] + " " + entry.get("group", "")
        ).casefold()
        if all(token in words for token in tokens):
            found.append(dict(entry))
    if tokens and not namespace:
        for extension in extensions:
            if all(
                token in (extension["name"] + " " + extension["description"]).casefold()
                for token in tokens
            ):
                found.append(
                    {
                        "path": "frostline " + extension["name"],
                        "description": extension["description"] + " (shell command)",
                        "signature": extension["example"],
                        "group": "cli",
                    }
                )
    end = offset + limit
    remaining = max(0, len(found) - end)
    return {
        "items": found[offset:end],
        "remaining": remaining,
        "next": end if remaining else None,
    }


def mismatch(value: object, shape: object) -> str | None:
    """Return the first failing property. An empty string means the value itself."""
    if isinstance(shape, list):
        # For a discriminated/structural union, prefer the shape with the same identifying fields.
        options = shape
        if isinstance(value, dict):
            objects = [part for part in shape if isinstance(part, dict)]
            matching = [
                part
                for part in objects
                if all(
                    key in value
                    and (
                        not isinstance(kind, str)
                        or not kind.startswith('"')
                        or mismatch(value[key], kind) is None
                    )
                    for key, kind in part.items()
                    if not key.endswith("?")
                )
            ]
            if matching:
                options = matching
        errors = [mismatch(value, part) for part in options]
        return (
            None if None in errors else next((error for error in errors if error), "")
        )
    if isinstance(shape, dict):
        if not isinstance(value, dict):
            return ""
        fields = {key.removesuffix("?"): kind for key, kind in shape.items()}
        for key in value:
            if key not in fields:
                return key if isinstance(key, str) else "<an option>"
        for key, kind in shape.items():
            name = key.removesuffix("?")
            if name not in value:
                if name == key:
                    return name
            elif (error := mismatch(value[name], kind)) is not None:
                return name + ("." + error if error else "")
        return None
    assert isinstance(shape, str)
    if shape in surface()["types"]:
        return mismatch(value, surface()["types"][shape])
    if shape.endswith("[]"):
        return (
            None
            if isinstance(value, list)
            and len(value) <= 32
            and all(mismatch(item, shape[:-2]) is None for item in value)
            else ""
        )
    if shape == "number":
        return (
            None
            if isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            else ""
        )
    if shape == "integer":
        return None if type(value) is int else ""
    if shape == "boolean":
        return None if type(value) is bool else ""
    if shape == "string":
        return None if isinstance(value, str) else ""
    literal = json.loads(shape)
    return None if type(value) is type(literal) and value == literal else ""


def route_args(method: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    positional = [method["selector"]] if "selector" in method else []
    positional.extend(args[key] for key in method.get("positionals", ()) if key in args)
    flags = {}
    for key, flag in method.get("options", {}).items():
        if key in args:
            value = args[key]
            if flag.startswith("!"):
                value = not value
            elif flag == "fields":
                if not value:
                    continue
                value = ",".join(value)
            flags[flag.removeprefix("!")] = value
    return {"pos": positional, "flags": flags}


ARTIFACT_TYPES = """
interface FrostlineArtifact {
  id: string;
  kind: "screenshot" | "recording" | "take" | "snapshot" | "report" | "output";
  bytes: number;
  created: string;
  run: string;
}
interface FrostlineArtifactRange { offset?: number; length?: number }
interface FrostlineArtifactPage { ok: true; artifacts: FrostlineArtifact[]; next: string | null }
interface FrostlineArtifactChunk {
  ok: true; artifact: FrostlineArtifact; offset: number; bytes: number; data_b64: string; next: number | null;
}
interface FrostlineArtifacts {
  list(options?: { cursor?: string; limit?: number }): FrostlineArtifactPage | FrostlineFailure;
  read(id: string, options?: { range?: FrostlineArtifactRange }): FrostlineArtifactChunk | FrostlineFailure;
}
""".strip()


def render_types(manifest: dict[str, Any], capabilities: tuple[str, ...] = ()) -> str:
    contract = manifest["code_mode"]
    catalog = contract["surface"]
    namespaces = catalog["namespaces"]
    methods = documented_methods(catalog, capabilities)
    lines = [
        "// Generated from verbs.json by generate_fl_types.py.",
        "// Device calls finish synchronously and their replies can also be awaited.",
        *(
            f"type {name} = {typescript(shape)};"
            for name, shape in catalog["types"].items()
        ),
        *contract["types"],
        *ARTIFACT_TYPES.splitlines(),
        *catalog["replies"],
        "",
        "interface FrostlineDevice {",
    ]
    for path, method in methods.items():
        if method["exposure"] == "core":
            lines.extend(
                [
                    f"  /** {method['description']} */",
                    "  " + declaration(path, method, prefix="") + ";",
                ]
            )
            for overload in method.get("overloads", ()):
                lines.append(
                    f"  {path}({overload}): {method['reply']} | {method['failure']};"
                )
    lines.extend(
        f"  readonly {ns}: Frostline{ns.title()}Namespace;" for ns in namespaces
    )
    lines.extend(["}", "declare const d: FrostlineDevice;", ""])
    for ns in namespaces:
        lines.append(f"interface Frostline{ns.title()}Namespace {{")
        namespace_methods = [
            (path.split(".", 1)[1], method)
            for path, method in methods.items()
            if path.startswith(ns + ".")
        ]
        for group in (None, "advanced"):
            members = [
                (name, method)
                for name, method in namespace_methods
                if method.get("group") == group
            ]
            if members and group == "advanced":
                lines.append("  // Advanced")
            for name, method in members:
                doc = description(f"{ns}.{name}", method).splitlines()
                if len(doc) == 1:
                    lines.append(f"  /** {doc[0]} */")
                else:
                    lines.extend(["  /**", *(f"   * {line}" for line in doc), "   */"])
                lines.append("  " + declaration(name, method, prefix="") + ";")
        lines.extend(["}", ""])
    lines += [
        "type FrostlineNamespace = " + " | ".join(map(json.dumps, namespaces)) + ";",
        "interface FrostlineSearchOptions { query?: string; namespace?: FrostlineNamespace; limit?: number; offset?: number }",
        'interface FrostlineSearchItem { path: string; description: string; signature: string; group?: "advanced" }',
        "interface FrostlineSearchPage { items: FrostlineSearchItem[]; remaining: number; next: number | null }",
        "declare function search(query?: string | FrostlineSearchOptions): FrostlineSearchPage;",
        "",
        *contract["reducers"],
    ]
    return "\n".join(lines) + "\n"
