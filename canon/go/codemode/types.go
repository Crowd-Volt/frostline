package codemode

import (
	"slices"
	"strings"
	"unicode"
)

// artifactTypes declares d.artifacts and fl.artifacts.
const artifactTypes = `interface FrostlineArtifact {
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
  list(options?: { cursor?: string; limit?: number }): FrostlineArtifactPage;
  read(id: string, options?: { range?: FrostlineArtifactRange }): FrostlineArtifactChunk;
}`

// Types renders fl.d.ts: the ambient declarations of d, search and fl for this kit.
func (s *Surface) Types() string {
	header := []string{
		"// Generated from verbs.json by generate_fl_types.py.",
		"// Device calls finish synchronously and their replies can also be awaited.",
	}
	for _, line := range s.catalog.strings("conventions") {
		header = append(header, "// "+line)
	}
	return s.declarations(header, nil, s.interfaces(documentedLines))
}

// declarations lays out a declaration file: its header, the catalog's types and replies, any extra types, the interfaces
// of d and its namespaces, search and fl.
func (s *Surface) declarations(header, extra, interfaces []string) string {
	lines := slices.Clone(header)
	for _, m := range s.catalog.get("types").members {
		lines = append(lines, "type "+m.key+" = "+typescript(m.value)+";")
	}
	lines = append(lines, s.contract.strings("types")...)
	lines = append(lines, strings.Split(artifactTypes, "\n")...)
	lines = append(lines, s.catalog.strings("replies")...)
	lines = append(lines, "")
	lines = append(lines, extra...)
	lines = append(lines, interfaces...)
	namespaces := s.Namespaces()
	quoted := make([]string, 0, len(namespaces))
	for _, namespace := range namespaces {
		quoted = append(quoted, pythonString(namespace, true))
	}
	lines = append(lines,
		"type FrostlineNamespace = "+strings.Join(quoted, " | ")+";",
		"interface FrostlineSearchOptions { query?: string; namespace?: FrostlineNamespace; limit?: number; offset?: number }",
		`interface FrostlineSearchItem { path: string; description: string; signature: string; group?: "advanced"; types?: string }`,
		"interface FrostlineSearchPage { items: FrostlineSearchItem[]; remaining: number; next: number | null }",
		"declare function search(query?: string | FrostlineSearchOptions): FrostlineSearchPage;",
		"",
	)
	lines = append(lines, s.contract.strings("reducers")...)
	return strings.Join(lines, "\n") + "\n"
}

// memberLines renders the interface members of one method: path is its catalog name, name the member it becomes.
type memberLines func(path, name string, method *value) []string

// interfaces renders FrostlineDevice and one interface per namespace.
func (s *Surface) interfaces(members memberLines) []string {
	lines := []string{"interface FrostlineDevice {"}
	documented := s.documented()
	for _, m := range documented {
		if m.value.text("exposure") == "core" {
			lines = append(lines, members(m.key, m.key, m.value)...)
		}
	}
	namespaces := s.Namespaces()
	for _, namespace := range namespaces {
		lines = append(lines, "  readonly "+namespace+": Frostline"+pythonTitle(namespace)+"Namespace;")
	}
	lines = append(lines, "}", "declare const d: FrostlineDevice;", "")
	for _, namespace := range namespaces {
		lines = append(lines, "interface Frostline"+pythonTitle(namespace)+"Namespace {")
		lines = append(lines, namespaceLines(namespace, documented, members)...)
		lines = append(lines, "}", "")
	}
	return lines
}

// documentedLines is a method as fl.d.ts shows it: its doc comment, its signature and its overloads. A core method's
// comment is its description alone; a namespace method's also lists its examples.
func documentedLines(path, name string, method *value) []string {
	doc := []string{method.text("description")}
	if path != name {
		doc = splitLines(description(path, method))
	}
	var lines []string
	if len(doc) == 1 {
		lines = append(lines, "  /** "+doc[0]+" */")
	} else {
		lines = append(lines, "  /**")
		for _, line := range doc {
			lines = append(lines, "   * "+line)
		}
		lines = append(lines, "   */")
	}
	lines = append(lines, "  "+declaration(name, method, "")+";")
	for _, overload := range method.strings("overloads") {
		lines = append(lines, "  "+name+"("+overload+"): "+method.text("reply")+";")
	}
	return lines
}

func namespaceLines(namespace string, documented []member, members memberLines) []string {
	var lines []string
	for _, group := range []string{"", "advanced"} {
		first := true
		for _, m := range documented {
			name, inNamespace := strings.CutPrefix(m.key, namespace+".")
			if !inNamespace || m.value.text("group") != group {
				continue
			}
			if group == "advanced" && first {
				lines = append(lines, "  // Advanced")
			}
			first = false
			lines = append(lines, members(m.key, name, m.value)...)
		}
	}
	return lines
}

// splitLines is Python's str.splitlines for the line breaks a description can hold.
func splitLines(text string) []string {
	lines := strings.Split(strings.ReplaceAll(text, "\r\n", "\n"), "\n")
	if len(lines) > 1 && lines[len(lines)-1] == "" {
		lines = lines[:len(lines)-1]
	}
	return lines
}

// pythonTitle is Python's str.title: the first letter of each run of letters upper case, the rest lower case.
func pythonTitle(word string) string {
	var out strings.Builder
	previousLetter := false
	for _, r := range word {
		if previousLetter {
			out.WriteRune(unicode.ToLower(r))
		} else {
			out.WriteRune(unicode.ToTitle(r))
		}
		previousLetter = unicode.IsLetter(r)
	}
	return out.String()
}
