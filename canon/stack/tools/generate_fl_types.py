"""Render the typed catalog and snapshot helpers as ambient declarations."""

import json
from pathlib import Path
from typing import Any

from frostline_code_mode import declaration, typescript

TOOLS = Path(__file__).resolve().parent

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


def render(manifest: dict[str, Any]) -> str:
    contract = manifest["code_mode"]
    catalog = contract["surface"]
    namespaces = catalog["namespaces"]
    methods = catalog["methods"]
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
        for path, method in methods.items():
            parent, _, name = path.partition(".")
            if parent == ns and name:
                lines.extend(
                    [
                        f"  /** {method['description']} */",
                        "  " + declaration(name, method, prefix="") + ";",
                    ]
                )
        lines.extend(["}", ""])
    lines += [
        "type FrostlineNamespace = " + " | ".join(map(json.dumps, namespaces)) + ";",
        "interface FrostlineSearchOptions { query?: string; namespace?: FrostlineNamespace; limit?: number; offset?: number }",
        "interface FrostlineSearchItem { path: string; description: string; signature: string }",
        "interface FrostlineSearchPage { items: FrostlineSearchItem[]; remaining: number; next: number | null }",
        "declare function search(query?: string | FrostlineSearchOptions): FrostlineSearchPage;",
        "",
        *contract["reducers"],
    ]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    manifest = json.loads((TOOLS / "verbs.json").read_text(encoding="utf-8"))
    (TOOLS / "fl.d.ts").write_text(render(manifest), encoding="utf-8")
