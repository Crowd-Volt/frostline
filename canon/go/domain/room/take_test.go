package room

import "testing"

const (
	capMB     = 3840
	capFrames = 50_000
)

// A take is held at what its call can write: --max-mb, else its seconds at its frame rate, and at the cap when the call does not bound it.
func TestSizeTake(t *testing.T) {
	atCap := Take{MB: capMB, Frames: capFrames}
	for name, tc := range map[string]struct {
		want func(Take) bool
		ask  TakeAsk
	}{
		"nothing is asked":        {func(got Take) bool { return got == atCap }, TakeAsk{}}, // no seconds: unreadable or none
		"ten seconds at default":  {func(got Take) bool { return got.MB > 64 && got.MB < 2000 && got.Frames > 600 && got.Frames < 800 }, TakeAsk{Seconds: 10}},
		"fps and seconds":         {func(got Take) bool { return got.MB < 1500 && got.Frames < 400 }, TakeAsk{Seconds: 60, FPS: 5}},
		"every is a rate":         {func(got Take) bool { return got.Frames < 200 }, TakeAsk{Seconds: 10, EveryMS: 200}},
		"raw frames are bigger":   {func(got Take) bool { return got.MB > 9000 || got == atCap }, TakeAsk{Seconds: 10, Raw: true}},
		"max-mb":                  {func(got Take) bool { return got.MB == 100 && got.Frames == capFrames }, TakeAsk{MaxMB: 100, Seconds: 1200}},
		"max-mb under the floor":  {func(got Take) bool { return got.MB == 64 }, TakeAsk{MaxMB: 1}},
		"max-mb over the cap":     {func(got Take) bool { return got == atCap }, TakeAsk{MaxMB: 1 << 30}},
		"a native take no length": {func(got Take) bool { return got == atCap }, TakeAsk{Native: true, NoLength: true}},
		"a day of frames":         {func(got Take) bool { return got == atCap }, TakeAsk{Seconds: 86400}},
		"not a number":            {func(got Take) bool { return got == atCap }, TakeAsk{Seconds: -1}},
	} {
		got := SizeTake(tc.ask, capMB, capFrames)
		if got.MB > capMB || got.Frames > capFrames || got.MB == 0 || !tc.want(got) {
			t.Errorf("%s: sized %+v", name, got)
		}
	}
	short, long := SizeTake(TakeAsk{Seconds: 5}, capMB, capFrames), SizeTake(TakeAsk{Seconds: 50}, capMB, capFrames)
	if short.Reserve(4096).Bytes >= long.Reserve(4096).Bytes {
		t.Errorf("5 s holds %d, 50 s holds %d", short.Reserve(4096).Bytes, long.Reserve(4096).Bytes)
	}
}

// The hold of a take is its folder and its tar, and an entry of each file.
func TestTakeReserve(t *testing.T) {
	got := Take{MB: 100, Frames: 10}.Reserve(4096)
	if want := (Usage{Bytes: 2*(100<<20) + 26*4096, Inodes: 26}); got != want {
		t.Fatalf("reserve %+v, want %+v", got, want)
	}
}
