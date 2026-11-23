"""Typed device catalog shared by discovery, declarations and the run broker."""

import functools
import json
import math
from pathlib import Path
from typing import Any

MANIFEST = Path(__file__).with_name("verbs.json")
DEFAULT_LIMIT = 20
MAX_LIMIT = 50


@functools.lru_cache(maxsize=1)
def surface() -> dict[str, Any]:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))["code_mode"]["surface"]


def methods() -> dict[str, Any]:
    return surface()["methods"]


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


@functools.lru_cache(maxsize=1)
def entries() -> tuple[dict[str, str], ...]:
    return tuple(
        {
            "path": f"d.{path}",
            "description": method["description"],
            "signature": declaration(path, method),
        }
        for path, method in methods().items()
    )


def execute_description() -> str:
    lines = [
        "Run a contained JavaScript or TypeScript check. Device calls finish synchronously.",
        "Core device methods:",
        *(entry["signature"] for entry in entries() if entry["path"].count(".") == 1),
        'Use search({namespace}) or search("query") in the script or call the MCP search tool:',
    ]
    for namespace, description in surface()["namespaces"].items():
        count = sum(path.startswith(namespace + ".") for path in methods())
        lines.append(f"d.{namespace} ({count}) · {description}")
    return "\n".join(lines)


def search(args: object) -> dict[str, Any]:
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
        raise ValueError("namespace must be frame, motion, net, state, device or test")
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
        words = (entry["path"] + " " + entry["description"]).casefold()
        if all(token in words for token in tokens):
            found.append(dict(entry))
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
    if shape == "string[]":
        return (
            None
            if isinstance(value, list)
            and len(value) <= 32
            and all(isinstance(item, str) for item in value)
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
                value = ",".join(value)
            flags[flag.removeprefix("!")] = value
    return {"pos": positional, "flags": flags}
