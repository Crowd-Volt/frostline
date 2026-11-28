package service

import (
	"reflect"
	"slices"
	"testing"

	"frostline/schema"
)

func TestEveryTapFieldIsClassified(t *testing.T) {
	t.Parallel()
	var fields []string
	typ := reflect.TypeFor[schema.TapArgs]()
	for i := range typ.NumField() {
		fields = append(fields, typ.Field(i).Name)
	}
	slices.Sort(fields)
	if known := TapRouteFields(); !slices.Equal(fields, known) {
		t.Fatalf("schema.TapArgs has fields %v, but the tap route classifies %v: say whether the Go tap serves the new field", fields, known)
	}
}

func TestTapRouteByFlagSet(t *testing.T) {
	t.Parallel()
	decode := SchemaDecoder(catalog(t), "tap")
	for _, tc := range []struct { //nolint:govet // table order
		name    string
		args    string
		env     map[string]string
		granted bool
		want    Impl
	}{
		{"coordinates", `{"x":10,"y":20}`, nil, true, ImplGo},
		{"defaults the front sends", `{"text":"General","contains":false,"count":1,"expect_change":false,"expect_gone":null,"gap":null,"hold":null,"keep_target":null,"no_wait":false,"only":null,"settle_timeout":null,"strict":false,"surprise_config":null,"verify_settle":false,"wait":0}`, nil, true, ImplGo},
		{"wait 3 with the defaults", `{"text":"General","wait":3,"expect_gone":null}`, nil, true, ImplLegacy},
		{"text", `{"text":"General"}`, nil, true, ImplGo},
		{"text with contains, nth, hold", `{"text":"Gen","contains":true,"nth":2,"hold":120}`, nil, true, ImplGo},
		{"no-wait", `{"x":1,"y":2,"no_wait":true}`, nil, true, ImplLegacy},
		{"no-wait only", `{"text":"A","no_wait":true,"only":"x"}`, nil, true, ImplLegacy},
		{"only needs no-wait", `{"text":"A","only":"x"}`, nil, true, ImplLegacy},
		{"settle timeout", `{"text":"A","settle_timeout":"wall:3s"}`, nil, true, ImplGo},
		{"settle timeout syntax", `{"text":"A","settle_timeout":"soon"}`, nil, true, ImplLegacy},
		{"reference", `{"x":"e12"}`, nil, true, ImplLegacy},
		{"expect change", `{"x":1,"y":2,"expect_change":true}`, nil, true, ImplLegacy},
		{"expect visible", `{"text":"A","expect_visible":["B"]}`, nil, true, ImplLegacy},
		{"strict", `{"text":"A","strict":true}`, nil, true, ImplLegacy},
		{"verify settle", `{"x":1,"y":2,"verify_settle":true}`, nil, true, ImplLegacy},
		{"wait", `{"text":"A","wait":3}`, nil, true, ImplLegacy},
		{"ocr only", `{"text":"A","ocr_only":true}`, nil, true, ImplLegacy},
		{"double tap", `{"x":1,"y":2,"count":2}`, nil, true, ImplLegacy},
		{"no grant", `{"x":10,"y":20}`, nil, false, ImplLegacy},
		{"python injector", `{"x":10,"y":20}`, map[string]string{"FROSTLINE_IOHID_INJECTOR": "1"}, true, ImplLegacy},
		{"python planner", `{"x":10,"y":20}`, map[string]string{"FROSTLINE_PLAN_NATIVE": "0"}, true, ImplLegacy},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			args, err := decode([]byte(tc.args))
			if err != nil {
				t.Fatal(err)
			}
			got, err := TapRoute(args, tc.granted, tc.env)
			if err != nil || got != tc.want {
				t.Fatalf("route %q, %v; want %q", got, err, tc.want)
			}
		})
	}
}

func TestSettleTimeBlockIsPythons(t *testing.T) {
	t.Parallel()
	decode := SchemaDecoder(catalog(t), "tap")
	for _, tc := range []struct { //nolint:govet // table order
		args  string
		scale int64
		want  tapDuration
	}{
		{`{"text":"A"}`, 1, tapDuration{Given: "5.0", AppMS: 5000, WallMS: 5000}},
		{`{"text":"A"}`, 4, tapDuration{Given: "5.0", AppMS: 5000, WallMS: 20000}},
		{`{"text":"A","settle_timeout":"wall:8s"}`, 4, tapDuration{Given: "wall:8s", AppMS: 2000, WallMS: 8000}},
		{`{"text":"A","settle_timeout":1.5}`, 1, tapDuration{Given: "1.5", AppMS: 1500, WallMS: 1500}},
	} {
		args, err := decode([]byte(tc.args))
		if err != nil {
			t.Fatal(err)
		}
		decoded, ok := args.(schemaArgs)
		if !ok {
			t.Fatalf("%s: decoded %T", tc.args, args)
		}
		typed, ok := decoded.typed.(*schema.TapArgs)
		if !ok {
			t.Fatalf("%s: decoded %T", tc.args, decoded.typed)
		}
		got := settleTime(typed.SettleTimeout, tc.scale)
		if got == nil || got.Base != "app" || got.Scale != tc.scale || got.Durations["settle_timeout"] != tc.want {
			t.Errorf("%s at x%d: %+v, want %+v", tc.args, tc.scale, got, tc.want)
		}
	}
}
