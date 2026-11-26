package main

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"math/rand/v2"
	"os/exec"
	"reflect"
	"strings"
	"testing"

	"frostline/domain/observe"
)

// pythonRoutes runs Python's own url_routes code on the same inputs.
const pythonRoutes = `
import json, plistlib, sys
sys.path.insert(0, "../../../stack/tools")
import frostline_open_url as U
import frostline_project as P
def schemes_of(doc):
    entries = doc.get("CFBundleURLTypes")
    arrays = [e.get("CFBundleURLSchemes") for e in entries if isinstance(e, dict)]
    return sorted({s.lower() for a in arrays if isinstance(a, list) for s in a if isinstance(s, str) and U.URL_SCHEME.fullmatch(s)})
cases = json.load(sys.stdin)
out = {"plists": [], "links": [], "routes": []}
for docs in cases["plists"]:
    row = {"docs": docs, "binary": plistlib.dumps(docs, fmt=plistlib.FMT_BINARY), "xml": plistlib.dumps(docs, fmt=plistlib.FMT_XML)}
    try: want = schemes_of(docs)
    except Exception: want = []
    row = {"binary": __import__("base64").b64encode(row["binary"]).decode(), "xml": __import__("base64").b64encode(row["xml"]).decode(), "want": want}
    out["plists"].append(row)
for link in cases["links"]:
    out["links"].append(U.link_scheme(link) or "")
schemes = cases["schemes"]
out["routes"] = [u for u in cases["routes"] if len(u) <= P.FIXTURE_ROUTE_MAX and U.link_scheme(u) in schemes]
json.dump(out, sys.stdout)
`

func TestURLRoutesMatchPython(t *testing.T) {
	t.Parallel()
	rng := rand.New(rand.NewPCG(7, 11)) //nolint:gosec // a fixed seed picks the same test inputs every run
	words := []string{"myapp", "MyApp", "x-callback-url", "a.b+c", "fb123", "9bad", "bad scheme", "", "ünï", "ok\n", "+x", "good-one", "a_b", "A", "z9"}
	entry := func() any {
		switch rng.IntN(6) {
		case 0:
			return "not a dict"
		case 1:
			return map[string]any{"CFBundleURLName": "x"}
		case 2:
			return map[string]any{"CFBundleURLSchemes": "myapp"}
		case 3:
			return map[string]any{"CFBundleURLSchemes": []any{words[rng.IntN(len(words))], 5, true, 1.5}}
		}
		list := []any{}
		for range 1 + rng.IntN(4) {
			list = append(list, words[rng.IntN(len(words))])
		}
		return map[string]any{"CFBundleURLSchemes": list, "CFBundleTypeRole": "Editor"}
	}
	var plists []any
	for range 80 {
		types := []any{}
		for range rng.IntN(4) {
			types = append(types, entry())
		}
		doc := map[string]any{"CFBundleIdentifier": "dev.x", "Number": 3, "Flag": true, "Nested": map[string]any{"a": []any{1, "two"}}}
		switch rng.IntN(8) {
		case 0:
			doc["CFBundleURLTypes"] = "bad"
		case 1:
			delete(doc, "CFBundleURLTypes")
		default:
			doc["CFBundleURLTypes"] = types
		}
		plists = append(plists, doc)
	}
	plists = append(plists, map[string]any{}, map[string]any{"CFBundleURLTypes": []any{}},
		map[string]any{"CFBundleURLTypes": []any{map[string]any{"CFBundleURLSchemes": []any{strings.Repeat("a", 300), "b" + strings.Repeat("é", 40)}}}})
	links := []string{"myapp://open", "MYAPP:x", "http://x", "a:", ":b", "bad scheme:x", "x:y z", "x:y\tz", "x:y\u200bz", "x:é", "9a:b", "ok:" + strings.Repeat("a", 4100), "x:\x00", "x:\u00a0y"}
	routes := []string{"myapp://a", "MyApp://b", "other://c", "myapp://" + strings.Repeat("a", 130), "myapp://é" + strings.Repeat("é", 100), "myapp: bad", "myapp://" + strings.Repeat("a", 112), "myapp://" + strings.Repeat("a", 113)}
	input, err := json.Marshal(map[string]any{"plists": plists, "links": links, "schemes": []string{"myapp"}, "routes": routes})
	if err != nil {
		t.Fatal(err)
	}
	cmd := exec.CommandContext(t.Context(), "python3", "-c", pythonRoutes) //nolint:gosec // fixed cross-language oracle
	cmd.Stdin = bytes.NewReader(input)
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	raw, err := cmd.Output()
	if err != nil {
		t.Fatalf("Python oracle: %v\n%s", err, stderr.String())
	}
	var want struct {
		Plists []struct {
			Binary, XML string
			Want        []string
		}
		Links  []string
		Routes []string
	}
	if err = json.Unmarshal(raw, &want); err != nil {
		t.Fatal(err)
	}
	for i, p := range want.Plists {
		for format, text := range map[string]string{"binary": p.Binary, "xml": p.XML} {
			data, decodeErr := base64.StdEncoding.DecodeString(text)
			if decodeErr != nil {
				t.Fatal(decodeErr)
			}
			if got := observe.URLSchemes(data); !reflect.DeepEqual(got, p.Want) {
				t.Errorf("plist %d (%s): schemes %v, Python %v", i, format, got, p.Want)
			}
		}
	}
	for i, link := range links {
		if got := observe.LinkScheme(link); got != want.Links[i] {
			t.Errorf("observe.LinkScheme(%q) = %q, Python %q", link, got, want.Links[i])
		}
	}
	if got := observe.FixtureRoutes(routes, []string{"myapp"}); !reflect.DeepEqual(got, want.Routes) {
		t.Errorf("fixture routes %v, Python %v", got, want.Routes)
	}
}
