package main

import (
	"encoding/json"
	"maps"
	"os"
	"testing"

	"frostline/schema"
	"frostline/service"
)

func TestNativeTapRegistersItsDecoder(t *testing.T) {
	t.Parallel()
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	row := catalog.Verbs["tap"]
	row.Impl = string(service.ImplGo)
	catalog.Verbs["tap"] = row
	decoders := service.SchemaDecoders(&catalog)
	maps.Copy(decoders, service.NativeDecoders(&catalog))
	natives, closeTap, err := nativeInput(t.Context(), nil, &catalog, testOwners(t), t.TempDir(), t.TempDir(), uint32(os.Getuid()), "owner", nil) //nolint:gosec // a uid
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		if err := closeTap(); err != nil {
			t.Error(err)
		}
	})
	decode := decoders["tap"]
	if decode == nil || handlersOf(natives.Verbs)["tap"] == nil {
		t.Fatal("native tap is missing its handler or decoder")
	}
	if _, err := decode(json.RawMessage(`{"x":201,"y":800,"no_settle":true}`)); err != nil {
		t.Fatalf("decode native tap: %v", err)
	}
}
