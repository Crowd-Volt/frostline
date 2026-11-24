package service

import (
	"os"
	"testing"

	"frostline/api/wire"
)

func TestLegacyInputRequiresTheGestureSlotAndARegularReadOnlyDescriptor(t *testing.T) {
	path := t.TempDir() + "/gesture.json"
	if err := os.WriteFile(path, []byte("{}"), 0o600); err != nil {
		t.Fatal(err)
	}
	input, err := os.Open(path) //nolint:gosec // test fixture
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = input.Close() }()
	pipe, writer, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = pipe.Close() }()
	defer func() { _ = writer.Close() }()
	slot := wire.FDSpec{Name: "path", Kind: wire.FDInFile}
	for _, tc := range []struct {
		verb    string
		impl    Impl
		files   []*os.File
		specs   []wire.FDSpec
		allowed bool
	}{
		{"multitouch", ImplLegacy, []*os.File{input}, []wire.FDSpec{slot}, true},
		{"multitouch", ImplLegacy, []*os.File{pipe}, []wire.FDSpec{slot}, false},
		{"multitouch", ImplLegacy, []*os.File{input}, []wire.FDSpec{{Name: "other", Kind: wire.FDInFile}}, false},
		{"multitouch", ImplLegacy, []*os.File{input}, []wire.FDSpec{{Name: "path", Kind: wire.FDInDir}}, false},
		{"multitouch", ImplLegacy, nil, nil, false},
		{"multitouch", ImplGo, []*os.File{input}, []wire.FDSpec{slot}, false},
		{"add", ImplLegacy, []*os.File{input}, []wire.FDSpec{{Name: "source", Kind: wire.FDInDir}}, true},
		{"add", ImplLegacy, []*os.File{input}, []wire.FDSpec{{Name: "source", Kind: wire.FDInFile}}, false},
		{"add", ImplLegacy, []*os.File{pipe}, []wire.FDSpec{{Name: "source", Kind: wire.FDInDir}}, false},
		{"add", ImplLegacy, nil, nil, false},
		{"devices", ImplLegacy, []*os.File{input}, []wire.FDSpec{slot}, false},
	} {
		err := checkLegacyInput(&Verb{Name: tc.verb, Impl: tc.impl}, tc.specs, tc.files)
		if tc.allowed != (err == nil) {
			t.Errorf("verb %s, slots %v, allowed %v: %v", tc.verb, tc.specs, tc.allowed, err)
		}
	}
}
