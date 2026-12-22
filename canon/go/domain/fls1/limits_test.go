package fls1

import (
	"errors"
	"math"
	"strconv"
	"testing"
)

// A node holds MaxAnimsPerNode animations and not one more; replacing one of them is no new one.
func TestANodeHoldsItsLimitOfAnimationsAndNoMore(t *testing.T) {
	t.Parallel()
	m := NewMirror()
	if err := m.Apply(t.Context(), snap(NodeOp{ID: 1, Ctx: 1})); err != nil {
		t.Fatal(err)
	}
	seq := uint32(1)
	put := func(k int) error {
		seq++
		return m.Apply(t.Context(), Commit{Seq: seq, Ops: []Op{AnimOp{ID: 1, Key: strconv.Itoa(k), Anim: anim(Basic{})}}})
	}
	for k := range MaxAnimsPerNode {
		if err := put(k); err != nil {
			t.Fatalf("animation %d: %v", k+1, err)
		}
	}
	if err := put(0); err != nil {
		t.Fatalf("replacing one of them: %v", err)
	}
	if err := put(MaxAnimsPerNode); !errors.Is(err, ErrScene) {
		t.Fatalf("animation %d: want ErrScene, got %v", MaxAnimsPerNode+1, err)
	}
}

// The clock's rate is 0 (stopped) to 64; what a guest writes outside that, or as no finite number, is refused before anything runs by it.
func TestAClocksRateIsBounded(t *testing.T) {
	t.Parallel()
	for scale, ok := range map[float32]bool{0: true, 1: true, 64: true, 64.5: false, -0.5: false} {
		if err := decodeRate(t, scale); (err == nil) != ok || !ok && !errors.Is(err, ErrEnum) {
			t.Errorf("rate %v: %v, want accepted=%v", scale, err, ok)
		}
	}
	for _, scale := range []float64{math.NaN(), math.Inf(1), math.Inf(-1)} {
		if err := decodeRate(t, float32(scale)); !errors.Is(err, ErrNonFinite) {
			t.Errorf("rate %v: %v", scale, err)
		}
	}
}

func decodeRate(t *testing.T, scale float32) error {
	t.Helper()
	b, err := AppendMessage(nil, Clock{Media: 1, MonoNS: 1, TimeScale: scale})
	if err != nil {
		t.Fatalf("encode %v: %v", scale, err)
	}
	_, err = Decode(b, &DefaultLimits)
	return err
}
