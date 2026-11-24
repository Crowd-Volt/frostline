package schema

import (
	"encoding/json"
	"testing"
)

func TestDecodeArgsRejectsWrongFieldNamesAndValues(t *testing.T) {
	testCases := []struct {
		verb string
		raw  string
	}{
		{"screenshot", `{"Scale": 1}`},
		{"screenshot", `{"scale": "1"}`},
		{"tap", `{"x": {"text": "@e4"}}`},
		{"up", `{"app_arg": [{"not_secret": "x"}]}`},
	}
	for _, test := range testCases {
		if _, err := DecodeArgs(test.verb, json.RawMessage(test.raw)); err == nil {
			t.Errorf("%s accepted %s", test.verb, test.raw)
		}
	}
}

func TestDecodeArgsKeepsOrderedLaunchArguments(t *testing.T) {
	args, err := DecodeArgs("up", json.RawMessage(`{"app_arg":["--mode",{"secret":"TOKEN"}]}`))
	if err != nil {
		t.Fatal(err)
	}
	launch, ok := args.(*UpArgs)
	if !ok || launch == nil {
		t.Fatalf("unexpected type %T", args)
	}
	if len(launch.AppArg) != 2 {
		t.Fatalf("unexpected arguments %+v", launch.AppArg)
	}
	raw, err := json.Marshal(launch.AppArg)
	if err != nil {
		t.Fatal(err)
	}
	if string(raw) != `["--mode",{"secret":"TOKEN"}]` {
		t.Fatalf("unexpected JSON %s", raw)
	}
}
