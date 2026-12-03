package gesture_test

import (
	_ "embed"
	"encoding/json"
	"testing"

	"frostline/domain/gesture"
)

// testdata/python_multitouch.json was recorded once from the Python planners (plan_multitouch_fit and plan_xctest_paths) at main
// b59f625b2, before `multitouch` moved to Go; testdata/record_multitouch.py records it.
//
//go:embed testdata/python_multitouch.json
var recordedMultitouch []byte

func samples(paths [][][3]float64) [][]gesture.Sample {
	out := make([][]gesture.Sample, len(paths))
	for i, f := range paths {
		for _, s := range f {
			out[i] = append(out[i], gesture.Sample{TMS: s[0], X: s[1], Y: s[2]})
		}
	}
	return out
}

func TestMultitouchPlansMatchPython(t *testing.T) {
	var recorded struct {
		Fit []struct {
			OK      *digest        `json:"ok"`
			Error   string         `json:"error"`
			Paths   [][][3]float64 `json:"paths"`
			FrameMS int64          `json:"frame_ms"`
			Used    int64          `json:"used"`
		} `json:"fit"`
		XCTest []struct {
			OK    *digest        `json:"ok"`
			Error string         `json:"error"`
			Paths [][][3]float64 `json:"paths"`
		} `json:"xctest"`
		Errors []struct {
			Planner string         `json:"planner"`
			Error   string         `json:"error"`
			Paths   [][][3]float64 `json:"paths"`
		} `json:"errors"`
	}
	if err := json.Unmarshal(recordedMultitouch, &recorded); err != nil {
		t.Fatal(err)
	}
	if len(recorded.Fit) < 90 || len(recorded.XCTest) < 45 || len(recorded.Errors) != 8 {
		t.Fatalf("recorded %d fit, %d xctest, %d error cases", len(recorded.Fit), len(recorded.XCTest), len(recorded.Errors))
	}
	for i, c := range recorded.Fit {
		steps, used, err := gesture.FitFingers(samples(c.Paths), c.FrameMS, 402, 874)
		if c.OK == nil {
			sameRefusal(t, "fit", c.Error, err)
			continue
		}
		if err != nil {
			t.Fatalf("fit case %d: %v", i, err)
		}
		if used != c.Used {
			t.Errorf("fit case %d: frame_ms %d, Python uses %d", i, used, c.Used)
		}
		if why := same(steps, c.OK); why != "" {
			t.Errorf("fit case %d (frame_ms %d): %s", i, c.FrameMS, why)
		}
	}
	for i, c := range recorded.XCTest {
		steps, err := gesture.PlanXCTest(samples(c.Paths), 402, 874)
		if c.OK == nil {
			sameRefusal(t, "xctest", c.Error, err)
			continue
		}
		if err != nil {
			t.Fatalf("xctest case %d: %v", i, err)
		}
		if why := same(steps, c.OK); why != "" {
			t.Errorf("xctest case %d: %s", i, why)
		}
	}
	for _, c := range recorded.Errors {
		var err error
		if c.Planner == "fit" {
			_, _, err = gesture.FitFingers(samples(c.Paths), 16, 402, 874)
		} else {
			_, err = gesture.PlanXCTest(samples(c.Paths), 402, 874)
		}
		sameRefusal(t, c.Planner, c.Error, err)
	}
}

func TestGestureFileRefusalsShowTheShape(t *testing.T) {
	for _, tc := range []struct{ file, want string }{
		{`[]`, "multitouch: no fingers. " + gesture.Shape},
		{`{"fingers": 3}`, "multitouch: no fingers. " + gesture.Shape},
		{`[[]]`, "multitouch: finger 1 is not a list of samples. " + gesture.Shape},
		{`[[[0, 1, 2], [5, 1]]]`, "multitouch: sample 2 of finger 1 is [5, 1], not [t_ms, x, y] or {t, x, y} (three numbers). " + gesture.Shape},
		{`[[[0, 1, 2], ["5", 1, 3]]]`, `multitouch: sample 2 of finger 1 is ["5", 1, 3], not [t_ms, x, y] or {t, x, y} (three numbers). ` + gesture.Shape},
		{`[[[0, true, 2], [5, 1, 3]]]`, "multitouch: sample 1 of finger 1 is [0, true, 2], not [t_ms, x, y] or {t, x, y} (three numbers). " + gesture.Shape},
	} {
		_, err := gesture.ParseGesture([]byte(tc.file))
		sameRefusal(t, tc.file, tc.want, err)
	}
	parsed, err := gesture.ParseGesture([]byte(`{"fingers": [[[0, 1, 2], [5, 3, 4.5]]], "frame_ms": 8, "semantics": "xctest"}`))
	if err != nil || len(parsed.Paths) != 1 || parsed.FrameMS != 8 || parsed.Semantics != "xctest" || parsed.Paths[0][1].Y != 4.5 {
		t.Fatalf("parsed %+v, %v", parsed, err)
	}
}
