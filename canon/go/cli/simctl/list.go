package simctl

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"slices"
	"strconv"
	"strings"
)

var sections = []string{"devicetypes", "runtimes", "devices", "pairs"} //nolint:gochecknoglobals // a constant list, in the order of the text

func (s *simctl) list(ctx context.Context, args []string) int {
	asJSON, available, section, search := false, false, "", ""
	for _, a := range args {
		switch {
		case a == "-j" || a == "--json":
			asJSON = true
		case a == "-v" || a == "-e" || a == "--no-escape-slashes":
		case strings.HasPrefix(a, "-"):
			return s.usage("list", "Unrecognized option: "+a)
		case section == "" && slices.Contains(sections, a):
			section = a
		case a == "available":
			available = true
		case search == "" && section != "":
			search = a
		default:
			return s.usage("list", "Unrecognized argument: "+a)
		}
	}
	_ = available // every one of them is
	kinds, runtimes, code := s.sets(ctx)
	if kinds == nil || len(runtimes) == 0 {
		return code
	}
	var all []device
	if section == "" || section == "devices" {
		if all, code = s.devices(ctx); all == nil {
			return code
		}
	}
	fits := func(words ...string) bool {
		return search == "" || slices.ContainsFunc(words, func(w string) bool { return strings.Contains(strings.ToLower(w), strings.ToLower(search)) })
	}
	kinds = slices.DeleteFunc(kinds, func(k kind) bool { return section == "devicetypes" && !fits(k.Name, k.identifier()) })
	named := slices.DeleteFunc(slices.Clone(runtimes), func(r runtime) bool {
		return section == "runtimes" && !fits("iOS "+r.version, r.identifier(), r.build)
	})
	all = slices.DeleteFunc(all, func(d device) bool {
		return !fits(d.kind.Name, d.udid, d.state, "iOS "+d.runtime.version, d.runtime.identifier())
	})
	if asJSON {
		return s.listJSON(section, kinds, runtimes, named, all)
	}
	for _, part := range sections {
		if section != "" && section != part {
			continue
		}
		switch part {
		case "devicetypes":
			s.say("== Device Types ==\n")
			for _, k := range kinds {
				s.say("%s (%s)\n", k.Name, k.identifier())
			}
		case "runtimes":
			s.say("== Runtimes ==\n")
			for _, r := range named {
				s.say("iOS %s (%s - %s) - %s\n", r.version, r.version, r.build, r.identifier())
			}
		case "devices":
			s.say("== Devices ==\n")
			for _, r := range runtimes {
				s.say("-- iOS %s --\n", r.version)
				for i := range all {
					d := &all[i]
					if d.runtime == r {
						s.say("    %s (%s) (%s) \n", d.kind.Name, d.udid, d.state)
					}
				}
			}
		case "pairs":
			s.say("== Device Pairs ==\n")
		}
	}
	return 0
}

func (s *simctl) say(format string, a ...any) { _, _ = fmt.Fprintf(s.Stdout, format, a...) }

// versionNumber is an iOS as Apple's lists count it: 26.5 is 0x1a0500.
func versionNumber(version string) int {
	var n [3]int
	_, _ = fmt.Sscanf(version+".0.0", "%d.%d.%d", &n[0], &n[1], &n[2])
	return n[0]<<16 | n[1]<<8 | n[2]
}

func family(k kind) string {
	first, _, _ := strings.Cut(k.Name, " ")
	return first
}

func (s *simctl) listJSON(section string, kinds []kind, runtimes, named []runtime, all []device) int {
	out := map[string]any{}
	if section == "" || section == "devicetypes" {
		list := []any{}
		for _, k := range kinds {
			least := ""
			if len(runtimes) > 0 {
				least = runtimes[0].version
			}
			if k.Requires != nil {
				least = *k.Requires
			}
			list = append(list, map[string]any{"bundlePath": "", "identifier": k.identifier(), "maxRuntimeVersion": 4294967295, "maxRuntimeVersionString": "65535.255.255",
				"minRuntimeVersion": versionNumber(least), "minRuntimeVersionString": threeParts(least), "modelIdentifier": k.Model, "name": k.Name, "productFamily": family(k)})
		}
		out["devicetypes"] = list
	}
	if section == "" || section == "runtimes" {
		list := []any{}
		for _, r := range named {
			types := []any{}
			for _, k := range kinds {
				if k.Requires == nil || compareVersions(r.version, *k.Requires) >= 0 {
					types = append(types, map[string]any{"bundlePath": "", "identifier": k.identifier(), "name": k.Name, "productFamily": family(k)})
				}
			}
			list = append(list, map[string]any{"buildversion": r.build, "bundlePath": "", "identifier": r.identifier(), "isAvailable": true, "isInternal": false, "lastUsage": map[string]any{},
				"name": "iOS " + r.version, "platform": "iOS", "runtimeRoot": "", "supportedArchitectures": []any{"arm64"}, "supportedDeviceTypes": types, "version": r.version})
		}
		out["runtimes"] = list
	}
	if section == "" || section == "devices" {
		of := map[string]any{}
		for _, r := range runtimes {
			list := []any{}
			for i := range all {
				d := &all[i]
				if d.runtime == r {
					list = append(list, map[string]any{"dataPath": "", "dataPathSize": 0, "deviceTypeIdentifier": d.kind.identifier(), "isAvailable": true, "logPath": "",
						"name": d.kind.Name, "state": d.state, "udid": d.udid})
				}
			}
			of[r.identifier()] = list
		}
		out["devices"] = of
	}
	if section == "" || section == "pairs" {
		out["pairs"] = map[string]any{}
	}
	var b bytes.Buffer
	appleJSON(&b, out, 0)
	b.WriteByte('\n')
	_, _ = io.Copy(s.Stdout, &b)
	return 0
}

func threeParts(version string) string {
	for strings.Count(version, ".") < 2 {
		version += ".0"
	}
	return version
}

// appleJSON writes V as Apple's simctl does: keys in order, a space on both sides of a colon, `\/` for a slash and an empty line in an empty group. Scripts search that text.
func appleJSON(b *bytes.Buffer, v any, depth int) {
	pad := strings.Repeat("  ", depth+1)
	group := func(open, end string, n int, each func(i int)) {
		b.WriteString(open + "\n")
		for i := range n {
			b.WriteString(pad)
			each(i)
			if i < n-1 {
				b.WriteByte(',')
			}
			b.WriteByte('\n')
		}
		if n == 0 {
			b.WriteByte('\n')
		}
		b.WriteString(pad[2:] + end)
	}
	switch v := v.(type) {
	case map[string]any:
		keys := slices.Sorted(mapKeys(v))
		group("{", "}", len(keys), func(i int) {
			appleJSON(b, keys[i], 0)
			b.WriteString(" : ")
			appleJSON(b, v[keys[i]], depth+1)
		})
	case []any:
		group("[", "]", len(v), func(i int) { appleJSON(b, v[i], depth+1) })
	case string:
		var text bytes.Buffer
		enc := json.NewEncoder(&text)
		enc.SetEscapeHTML(false)
		_ = enc.Encode(v)
		b.WriteString(strings.ReplaceAll(strings.TrimSuffix(text.String(), "\n"), "/", `\/`))
	case int:
		b.WriteString(strconv.Itoa(v))
	case bool:
		b.WriteString(strconv.FormatBool(v))
	}
}
