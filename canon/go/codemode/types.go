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
		"// Generated from verbs.json: go test ./codemode -run TypesFile -update (in canon/go).",
		"// Device calls finish synchronously and their replies can also be awaited.",
	}
	for _, line := range s.catalog.strings("conventions") {
		header = append(header, "// "+line)
	}
	if s.devices == nil {
		return s.declarations(header, nil, s.interfaces(documentedLines, signatureLines), "")
	}
	return s.declarations(header, []string{DeviceNameDeclaration(s.devices)}, s.interfaces(documentedLines, signatureLines), deviceNameType)
}

// declarations lays out a declaration file: its header, the catalog's types and replies, any extra types, the interfaces
// of d and its namespaces, search and fl.
func (s *Surface) declarations(header, extra, interfaces []string, omit string) string {
	lines := slices.Clone(header)
	for _, m := range s.catalog.get("types").members {
		if m.key != omit {
			lines = append(lines, "type "+m.key+" = "+typescript(m.value)+";")
		}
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
		"interface FrostlineSearchOptions { query?: string; namespace?: FrostlineNamespace; limit?: number; offset?: number; /** every method whole, not only the best match */ verbose?: boolean }",
		`interface FrostlineSearchItem { path: string; description: string; signature: string; group?: "advanced"; types?: string }`,
		"interface FrostlineSearchPage { items: FrostlineSearchItem[]; remaining: number; next: number | null; note?: string }",
		"declare function search(query?: string | FrostlineSearchOptions): FrostlineSearchPage;",
		"",
	)
	lines = append(lines, s.contract.strings("reducers")...)
	return strings.Join(lines, "\n") + "\n"
}

// memberLines renders the interface members of one method: path is its catalog name, name the member it becomes.
type memberLines func(path, name string, method *value) []string

// interfaces renders FrostlineDevice and one interface per namespace, then FrostlineGroup (d.all), whose members group renders.
func (s *Surface) interfaces(members, group memberLines) []string {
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
	return append(lines, groupLines(namespaces, documented, group)...)
}

// signatureLines is a method's signature and overloads with no comment: a group's members (fl.d.ts documents each once, on d).
func signatureLines(_, name string, method *value) []string {
	lines := []string{"  " + declaration(name, method, "") + ";"}
	for _, overload := range method.strings("overloads") {
		lines = append(lines, "  "+name+"("+overload+"): "+method.text("reply")+";")
	}
	return lines
}

// groupLines declares FrostlineGroup (d.all) and one group interface per namespace: each method the catalog marks fanout, its
// reply wrapped in FrostlineGroupResult. A signature that takes a function (a predicate wait) is one device's, not a group's.
func groupLines(namespaces []string, documented []member, members memberLines) []string {
	var fanout []member
	for _, m := range documented {
		if flag := m.value.get("fanout"); flag.kind == kindBool && flag.boolean {
			fanout = append(fanout, member{key: m.key, value: grouped(m.value)})
		}
	}
	var spaces []string
	for _, namespace := range namespaces {
		if slices.ContainsFunc(fanout, func(m member) bool { return strings.HasPrefix(m.key, namespace+".") }) {
			spaces = append(spaces, namespace)
		}
	}
	lines := []string{"interface FrostlineGroup {", "  readonly members: FrostlineDevice[];"}
	for _, scope := range append([]string{""}, spaces...) {
		if scope != "" {
			lines = append(lines, "}", "interface Frostline"+pythonTitle(scope)+"Group {")
		}
		for _, m := range fanout {
			cut := strings.LastIndex(m.key, ".")
			if cut < 0 && scope == "" || cut >= 0 && m.key[:cut] == scope {
				lines = append(lines, members("group."+m.key, m.key[cut+1:], m.value)...)
			}
		}
		if scope == "" {
			for _, namespace := range spaces {
				lines = append(lines, "  readonly "+namespace+": Frostline"+pythonTitle(namespace)+"Group;")
			}
		}
	}
	return append(lines, "}", "")
}

// grouped is a method as a group declares it: its reply wrapped in FrostlineGroupResult, without the signatures that take a
// function.
func grouped(method *value) *value {
	out := &value{kind: kindObject}
	for _, m := range method.members {
		switch m.key {
		case "reply":
			m = member{key: m.key, value: &value{kind: kindString, str: "FrostlineGroupResult<" + m.value.str + ">"}}
		case "overloads", "apart":
			kept := &value{kind: kindArray}
			for _, item := range m.value.items {
				if !strings.Contains(item.str, "=>") {
					kept.items = append(kept.items, item)
				}
			}
			m = member{key: m.key, value: kept}
		}
		out.members = append(out.members, m)
	}
	return out
}

// documentedLines is a method as fl.d.ts shows it: its doc comment, its signature and its overloads. A core method's
// comment is its description alone; a namespace method's also lists its examples.
func documentedLines(path, name string, method *value) []string {
	doc := []string{method.text("description")}
	if path != name {
		doc = splitLines(description(method))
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
