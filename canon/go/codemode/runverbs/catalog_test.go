package runverbs

import (
	"bytes"
	"encoding/json"
	"flag"
	"os"
	"reflect"
	"testing"

	"frostline/codemode/runjson"
)

var update = flag.Bool("update", false, "rewrite catalog.json from verbs.json") //nolint:gochecknoglobals // a test flag

const verbsJSON = "../../../stack/tools/verbs.json"

// plain is an ordered catalog value as a decoded runjson value.
func plain(v any) any {
	switch x := v.(type) {
	case *Ordered:
		out := runjson.Object{}
		for _, key := range x.Keys() {
			item, _ := x.Get(key)
			out[key] = plain(item)
		}
		return out
	case []any:
		out := make([]any, len(x))
		for i, item := range x {
			out[i] = plain(item)
		}
		return out
	}
	return v
}

// catalogOf is the catalog table of a verbs.json: what catalog.json holds.
func catalogOf(t *testing.T, verbs []byte) runjson.Object {
	t.Helper()
	root, err := decodeOrdered(verbs)
	if err != nil {
		t.Fatal(err)
	}
	manifest, _ := root.(*Ordered)
	ops, ok := manifest.Object("operations")
	if !ok {
		t.Fatal("verbs.json has no operations")
	}
	names, pinned, routes, routeOps := []any{}, runjson.Object{}, runjson.Object{}, runjson.Object{}
	for _, name := range ops.Keys() {
		op, _ := ops.Object(name)
		names = append(names, name)
		guard, _ := op.Object("guard")
		if rule, ok := guard.Object("serve_pinned"); ok && len(rule.Keys()) > 0 {
			spelled := []any{}
			args, _ := op.Get("args")
			list, _ := args.([]any)
			for _, arg := range list {
				a, _ := arg.(*Ordered)
				flags, _ := a.Get("flags")
				spelled = append(spelled, plain(flags).([]any)...) //nolint:forcetypeassert // an argument's flags are a list
			}
			pinned[name] = runjson.Object{"rule": plain(rule), "flags": spelled}
		}
		opRoutes, _ := op.Object("routes")
		for _, routeName := range opRoutes.Keys() {
			route, _ := opRoutes.Object(routeName)
			scope, _ := guard.Get("serve_scope")
			entry := runjson.Object{"scope": scope}
			for key, value := range plain(route).(runjson.Object) { //nolint:forcetypeassert // an *Ordered is an object
				entry[key] = value
			}
			routes[routeName] = entry
			routeOps[routeName] = name
		}
	}
	return runjson.Object{"names": names, "pinned": pinned, "routes": routes, "route_operations": routeOps}
}

// TestCatalogTableIsVerbsJSON keeps catalog.json in step with verbs.json; go test -run CatalogTable -update rewrites it.
func TestCatalogTableIsVerbsJSON(t *testing.T) {
	verbs, err := os.ReadFile(verbsJSON)
	if err != nil {
		t.Fatal(err)
	}
	want := catalogOf(t, verbs)
	if *update {
		var out bytes.Buffer
		encoder := json.NewEncoder(&out)
		encoder.SetEscapeHTML(false)
		encoder.SetIndent("", " ")
		if encodeErr := encoder.Encode(want); encodeErr != nil {
			t.Fatal(encodeErr)
		}
		if writeErr := os.WriteFile("catalog.json", out.Bytes(), 0o600); writeErr != nil {
			t.Fatal(writeErr)
		}
		return
	}
	got, err := runjson.Decode(catalogJSON)
	if err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(got, any(want)) {
		t.Fatal("catalog.json is not verbs.json's: go test ./codemode/runverbs -run CatalogTable -update")
	}
	if len(Routes()) == 0 || len(table().Pinned) == 0 {
		t.Fatal("the embedded table is empty")
	}
}
