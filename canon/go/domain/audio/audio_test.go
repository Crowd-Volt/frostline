package audio

import "testing"

// A device's own device.json: the epoch holds a timebase pair beside the clocks, which is no number.
func TestEpochReadsTheClocksOfARealDevice(t *testing.T) {
	t.Parallel()
	meta := ParseMeta([]byte(`{"rate":48000,"epoch":{"mach":12388604951336,"timebase":[1,1],"monotonic_ns":12388604955000,"realtime_ns":1796043596633509000}}`))
	if got, ok := meta.Epoch("monotonic_ns"); !ok || got != 12388604955000 {
		t.Errorf("monotonic_ns = %d, %v", got, ok)
	}
	if got, ok := meta.Epoch("mach"); !ok || got != 12388604951336 {
		t.Errorf("mach = %d, %v", got, ok)
	}
	if _, ok := meta.Epoch("missing"); ok {
		t.Error("a clock the epoch lacks was found")
	}
	if _, ok := ParseMeta([]byte(`{"epoch":5}`)).Epoch("monotonic_ns"); ok {
		t.Error("an epoch that is no object was read")
	}
}
