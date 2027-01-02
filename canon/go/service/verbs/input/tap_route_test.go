package inputverbs

import (
	"reflect"
	"slices"
	"testing"

	"frostline/schema"
	"frostline/service"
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
	decode := service.SchemaDecoder(catalog(t), "tap")
	for _, tc := range []struct { //nolint:govet // table order
		name string
		args string
		env  map[string]string
		want service.Impl
	}{
		{"coordinates", `{"x":10,"y":20}`, nil, service.ImplGo},
		{"defaults the front sends", `{"text":"General","contains":false,"count":1,"expect_change":false,"expect_gone":null,"hold_ms":null,"index":null,"settle":false,"only":null,"scroll":0,"strict":false,"surprise_config":null,"wait":0}`, nil, service.ImplGo},
		{"wait 3 with the defaults", `{"text":"General","wait":3,"expect_gone":null}`, nil, service.ImplLegacy},
		{"text", `{"text":"General"}`, nil, service.ImplGo},
		{"text with contains, index, hold", `{"text":"Gen","contains":true,"index":2,"hold_ms":120}`, nil, service.ImplGo},
		{"settle", `{"x":1,"y":2,"settle":true}`, nil, service.ImplGo},
		{"settle only", `{"text":"A","settle":true,"only":"x"}`, nil, service.ImplLegacy},
		{"only", `{"text":"A","only":"x"}`, nil, service.ImplLegacy},
		{"label", `{"x":"General"}`, nil, service.ImplGo},
		{"label with every option", `{"x":"Done","contains":true,"index":1,"wait":3,"scroll":5,"hold_ms":120,"settle":true,"expect_visible":["B"],"expect_timeout":4,"strict":true,"step":"s"}`, nil, service.ImplGo},
		{"label with a long hold", `{"x":"Done","hold_ms":20000}`, nil, service.ImplGo},
		{"filmed", `{"x":10,"y":20,"frames":8}`, nil, service.ImplGo},
		{"filmed, by reference", `{"x":"e12","frames":8}`, nil, service.ImplGo},
		{"filmed, with an expectation", `{"x":1,"y":2,"frames":8,"expect_visible":["B"]}`, nil, service.ImplGo},
		{"reference", `{"x":"e12"}`, nil, service.ImplLegacy},
		{"expect change", `{"x":1,"y":2,"expect_change":true}`, nil, service.ImplLegacy},
		{"expect visible", `{"text":"A","expect_visible":["B"]}`, nil, service.ImplLegacy},
		{"strict", `{"text":"A","strict":true}`, nil, service.ImplLegacy},
		{"wait", `{"text":"A","wait":3}`, nil, service.ImplLegacy},
		{"double tap", `{"x":1,"y":2,"count":2}`, nil, service.ImplLegacy},
		{"python injector", `{"x":10,"y":20}`, map[string]string{"FROSTLINE_IOHID_INJECTOR": "1"}, service.ImplLegacy},
		{"python planner", `{"x":10,"y":20}`, map[string]string{"FROSTLINE_PLAN_NATIVE": "0"}, service.ImplLegacy},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			args, err := decode([]byte(tc.args))
			if err != nil {
				t.Fatal(err)
			}
			got, err := TapRoute(args, tc.env)
			if err != nil || got != tc.want {
				t.Fatalf("route %q, %v; want %q", got, err, tc.want)
			}
		})
	}
}

func TestSettleTimeBlockIsPythons(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct { //nolint:govet // a test table, one row per line
		scale int64
		want  service.Duration
	}{
		{1, service.Duration{Given: "5.0", AppMS: 5000, WallMS: 5000}},
		{4, service.Duration{Given: "5.0", AppMS: 5000, WallMS: 20000}},
	} {
		got := settleTime(tc.scale)
		if got == nil || got.Base != "app" || got.Scale != tc.scale || got.Durations["settle_timeout"] != tc.want {
			t.Errorf("at x%d: %+v, want %+v", tc.scale, got, tc.want)
		}
	}
}
