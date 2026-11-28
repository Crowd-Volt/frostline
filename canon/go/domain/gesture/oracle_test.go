package gesture_test

import (
	"crypto/sha256"
	_ "embed"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"reflect"
	"testing"

	"frostline/domain/gesture"
)

// testdata/python_planners.json was recorded once from the Python planners (plan_swipe,
// plan_keys, key_chord, parse_key_timeline, plan_key_timeline, plan_multitouch_fit, dur) at main 1c83f672d, before `swipe`
// and `key` moved to Go. A digest is the step count, a hash of every step's kind, delay, arg and reserved, the positions of
// about 24 steps and the sums of all positions.

type digest struct {
	Shape string       `json:"shape"`
	At    [][3]float64 `json:"at"`
	Sum   [2]float64   `json:"sum"`
	N     int          `json:"n"`
}

// same says how a plan differs from Python's, or "" when it does not. Positions may differ by what the last bits of an eased
// curve add up to, far below anything a touch can show.
func same(steps []gesture.Step, want *digest) string {
	if len(steps) != want.N {
		return fmt.Sprintf("%d steps, Python plans %d", len(steps), want.N)
	}
	hash := sha256.New()
	var sumX, sumY float64
	for _, s := range steps {
		var row []byte
		for _, v := range []uint32{uint32(s.Kind), s.Delay, s.Arg, s.Reserved} {
			row = binary.LittleEndian.AppendUint32(row, v)
		}
		_, _ = hash.Write(row)
		sumX, sumY = sumX+s.X, sumY+s.Y
	}
	if got := hex.EncodeToString(hash.Sum(nil)); got != want.Shape {
		return "a step's kind, delay or key differs"
	}
	for _, point := range want.At {
		s := steps[int(point[0])]
		if math.Abs(s.X-point[1]) > 1e-9 || math.Abs(s.Y-point[2]) > 1e-9 {
			return fmt.Sprintf("step %v is at %v,%v, Python puts it at %v,%v", point[0], s.X, s.Y, point[1], point[2])
		}
	}
	if math.Abs(sumX-want.Sum[0]) > 1e-5 || math.Abs(sumY-want.Sum[1]) > 1e-5 {
		return "the positions' sums differ"
	}
	return ""
}

//go:embed testdata/python_planners.json
var recordedPlans []byte

func corpus(t *testing.T, into any) {
	t.Helper()
	if err := json.Unmarshal(recordedPlans, into); err != nil {
		t.Fatal(err)
	}
}

func sameRefusal(t *testing.T, name, want string, err error) {
	t.Helper()
	var usage *gesture.UsageError
	if !errors.As(err, &usage) || usage.Message != want {
		t.Errorf("%s: error %v, Python refuses with %q", name, err, want)
	}
}

func TestSwipePlansMatchPython(t *testing.T) {
	var recorded struct {
		Swipe []struct {
			OK     *digest `json:"ok"`
			Kicked *bool   `json:"kicked"`
			Error  string  `json:"error"`
			Ease   string  `json:"ease"`
			X0     float64 `json:"x0"`
			Y0     float64 `json:"y0"`
			X1     float64 `json:"x1"`
			Y1     float64 `json:"y1"`
			MS     int64   `json:"ms"`
			Kick   bool    `json:"kick"`
		} `json:"swipe"`
	}
	corpus(t, &recorded)
	if len(recorded.Swipe) < 70 {
		t.Fatalf("only %d recorded swipes", len(recorded.Swipe))
	}
	for i, c := range recorded.Swipe {
		swipe := gesture.Swipe{X0: c.X0, Y0: c.Y0, X1: c.X1, Y1: c.Y1, MS: c.MS, Ease: c.Ease, NoKick: !c.Kick}
		steps, err := swipe.Plan()
		if c.OK == nil {
			sameRefusal(t, c.Ease, c.Error, err)
			continue
		}
		if err != nil {
			t.Fatalf("case %d: %v", i, err)
		}
		if why := same(steps, c.OK); why != "" {
			t.Errorf("case %d %+v: %s", i, swipe, why)
		}
		if kicked, _ := swipe.Kicked(); kicked != *c.Kicked {
			t.Errorf("case %d: kicked %v", i, kicked)
		}
	}
}

func TestKeyPlansMatchPython(t *testing.T) {
	var recorded struct {
		Keys []struct { //nolint:govet // corpus order
			digest
			Usages []uint32 `json:"usages"`
			Hold   int64    `json:"hold"`
			Gap    int64    `json:"gap"`
		} `json:"keys"`
		Edges []struct { //nolint:govet // corpus order
			digest
			Usages []uint32 `json:"usages"`
			Count  int64    `json:"count"`
			Hold   int64    `json:"hold"`
			Gap    int64    `json:"gap"`
			Total  int64    `json:"total"`
		} `json:"edges"`
		Chord []struct {
			Spec  string  `json:"spec"`
			Error string  `json:"error"`
			OK    [][]any `json:"ok"`
		} `json:"chord"`
	}
	corpus(t, &recorded)
	for _, c := range recorded.Keys {
		if why := same(gesture.Taps(c.Usages, c.Hold, c.Gap), &c.digest); why != "" {
			t.Errorf("plan_keys %v: %s", c.Usages, why)
		}
	}
	for _, c := range recorded.Edges {
		steps, total := gesture.PlanEdges(gesture.ChordEdges(c.Usages, c.Count, c.Hold, c.Gap))
		if why := same(steps, &c.digest); why != "" || total != c.Total {
			t.Errorf("chord %+v: %s (total %d, Python %d)", c.Usages, why, total, c.Total)
		}
	}
	for _, c := range recorded.Chord {
		chord, err := gesture.Chord(c.Spec)
		if c.Error != "" {
			sameRefusal(t, c.Spec, c.Error, err)
			continue
		}
		got := make([][]any, len(chord))
		for i, key := range chord {
			got[i] = []any{key.Name, float64(key.Usage)}
		}
		if err != nil || !reflect.DeepEqual(got, c.OK) {
			t.Errorf("key_chord %q: %v %v, want %v", c.Spec, got, err, c.OK)
		}
	}
}

func TestKeyTimelinesMatchPython(t *testing.T) {
	var recorded struct {
		Timeline []struct {
			OK *struct { //nolint:govet // corpus order
				digest
				Names []gesture.Held `json:"names"`
				Total int64          `json:"total"`
			} `json:"ok"`
			Spec  string `json:"spec"`
			Error string `json:"error"`
		} `json:"timeline"`
	}
	corpus(t, &recorded)
	parse := func(value, what string) (int64, error) {
		parsed, err := gesture.ParseTime(value, what, "ms", 1)
		if err != nil {
			return 0, err
		}
		return parsed.Millis(what)
	}
	for _, c := range recorded.Timeline {
		edges, held, err := gesture.Timeline(c.Spec, parse)
		if c.OK == nil {
			sameRefusal(t, c.Spec, c.Error, err)
			continue
		}
		if err != nil {
			t.Fatalf("%q: %v", c.Spec, err)
		}
		steps, total := gesture.PlanEdges(edges)
		if why := same(steps, &c.OK.digest); why != "" || total != c.OK.Total || !reflect.DeepEqual(held, c.OK.Names) {
			t.Errorf("%q: %s; total %d %v, Python %d %v", c.Spec, why, total, held, c.OK.Total, c.OK.Names)
		}
	}
}

func TestDragPlansAndDurationsMatchPython(t *testing.T) {
	var recorded struct {
		Drag []struct {
			OK    *digest `json:"ok"`
			Error string  `json:"error"`
			X0    float64 `json:"x0"`
			Y0    float64 `json:"y0"`
			X1    float64 `json:"x1"`
			Y1    float64 `json:"y1"`
			Hold  int64   `json:"hold"`
			MS    int64   `json:"ms"`
			After int64   `json:"after"`
		} `json:"drag"`
		Time []struct {
			OK    *gesture.Time `json:"ok"`
			Value string        `json:"value"`
			Unit  string        `json:"unit"`
			Error string        `json:"error"`
			Scale int64         `json:"scale"`
		} `json:"time"`
	}
	corpus(t, &recorded)
	for _, c := range recorded.Drag {
		steps, err := gesture.PlanDrag(gesture.DragPath(c.X0, c.Y0, c.X1, c.Y1, c.Hold, c.MS, c.After), 402, 874)
		if c.OK == nil || c.Hold+c.MS+c.After > gesture.PathMaxMS {
			if err == nil {
				t.Errorf("drag %+v was not refused", c)
			}
			continue
		}
		if err != nil {
			t.Errorf("drag hold %d move %d after %d: %v", c.Hold, c.MS, c.After, err)
		} else if why := same(steps, c.OK); why != "" {
			t.Errorf("drag hold %d move %d after %d: %s", c.Hold, c.MS, c.After, why)
		}
	}
	for _, c := range recorded.Time {
		got, err := gesture.ParseTime(c.Value, "x", c.Unit, c.Scale)
		if c.OK == nil {
			sameRefusal(t, c.Value, c.Error, err)
		} else if err != nil || got != *c.OK {
			t.Errorf("%q: %+v %v, want %+v", c.Value, got, err, *c.OK)
		}
	}
}
