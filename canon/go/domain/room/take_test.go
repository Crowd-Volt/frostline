package room

import (
	"strings"
	"testing"
	"time"
)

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
		"nothing is asked":         {func(got Take) bool { return got == atCap }, TakeAsk{}}, // no seconds: unreadable or none
		"ten seconds at default":   {func(got Take) bool { return got.MB > 64 && got.MB < 2000 && got.Frames > 1200 && got.Frames < 1400 }, TakeAsk{Seconds: 10}},
		"fps and seconds":          {func(got Take) bool { return got.MB < 1500 && got.Frames < 400 }, TakeAsk{Seconds: 60, FPS: 5}},
		"native frames are bigger": {func(got Take) bool { return got.MB == capMB && got.Frames < 1400 }, TakeAsk{Seconds: 10, Native: true}},
		"max-mb":                   {func(got Take) bool { return got.MB == 100 && got.Frames == capFrames }, TakeAsk{MaxMB: 100, Seconds: 1200}},
		"max-mb and seconds":       {func(got Take) bool { return got.MB == 512 && got.Frames > 25*120 && got.Frames < 3300 }, TakeAsk{MaxMB: 512, Seconds: 25}},
		"max-mb and the layers":    {func(got Take) bool { return got.MB == 512+64 }, TakeAsk{MaxMB: 512, Seconds: 25, Layers: true}},
		"max-mb, no length":        {func(got Take) bool { return got.MB == 512 && got.Frames == capFrames }, TakeAsk{MaxMB: 512, Native: true, NoLength: true}},
		"layers stay in the cap":   {func(got Take) bool { return got == atCap }, TakeAsk{MaxMB: capMB, Seconds: 1200, Layers: true}},
		"max-mb under the floor":   {func(got Take) bool { return got.MB == 64 }, TakeAsk{MaxMB: 1}},
		"max-mb over the cap":      {func(got Take) bool { return got == atCap }, TakeAsk{MaxMB: 1 << 30}},
		"a native take no length":  {func(got Take) bool { return got == atCap }, TakeAsk{Native: true, NoLength: true}},
		"a day of frames":          {func(got Take) bool { return got == atCap }, TakeAsk{Seconds: 86400}},
		"not a number":             {func(got Take) bool { return got == atCap }, TakeAsk{Seconds: -1}},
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

// The hold of a recording take is its folder and an entry of each file; its tar is held when it is made, for what the take wrote.
func TestTakeReserve(t *testing.T) {
	got := Take{MB: 100, Frames: 10}.Reserve(4096)
	if want := (Usage{Bytes: 100<<20 + 26*4096, Inodes: 26}); got != want {
		t.Fatalf("reserve %+v, want %+v", got, want)
	}
	// A block over 64 KiB is a record: small files do not fill one, and large ones are rounded up by less than themselves.
	for name, tc := range map[string]struct {
		take        Take
		block, want uint64
	}{
		"64 KiB blocks are blocks":      {Take{MB: 100, Frames: 10_000}, 64 << 10, 100<<20 + 10_016*64<<10},
		"few files, a record each":      {Take{MB: 100, Frames: 10}, 128 << 10, 100<<20 + 26*128<<10},
		"many files, their own sectors": {Take{MB: 100, Frames: 10_000}, 128 << 10, 2*100<<20 + 10_016*16<<10},
		"a volume of 1 MiB records":     {Take{MB: 100, Frames: 10_000}, 1 << 20, 2*100<<20 + 10_016*16<<10},
	} {
		if got := tc.take.Reserve(tc.block); got.Bytes != tc.want || got.Inodes != tc.take.Frames+16 {
			t.Errorf("%s: reserve %+v, want %d bytes", name, got, tc.want)
		}
	}
	if got, want := TarReserve(10<<20, 30, 4096), (Usage{Bytes: 10<<20 + 30*1024 + 1024 + 4096, Inodes: 1}); got != want {
		t.Fatalf("tar reserve %+v, want %+v", got, want)
	}
}

// #3010: an open-ended native take (no --seconds, no --max-mb) is held at what its folder may reach, not at twice that: two runs
// of the user checks side by side, each with an open-ended native take and an open-ended --layers take at once, fit one account's
// 20 GiB share (12-14 lab 3: the fourth was refused "no room" with 192 GB free).
func TestOpenEndedTakesOfTwoRunsFitOneShare(t *testing.T) {
	const capMB, capFrames, block = 3840, 50_000, 4096
	native := SizeTake(TakeAsk{Native: true, NoLength: true}, capMB, capFrames).Reserve(block)
	layers := SizeTake(TakeAsk{Seconds: 10}, capMB, capFrames).Reserve(block) // a take with no --seconds is sized at the default 10 s
	if native.Bytes > (capMB<<20)+(capFrames+takeNoteEntries)*block {
		t.Fatalf("an open-ended native take holds %d bytes, more than its folder can reach", native.Bytes)
	}
	if two := 2 * (native.Bytes + layers.Bytes); two > 20<<30 {
		t.Fatalf("two runs' open-ended takes hold %.1f GiB, past a 20 GiB share", float64(two)/(1<<30))
	}
}

// A refusal that the caller's own calls in progress cause says how many they are and how much they hold, and tells the caller to wait.
func TestARefusalNamesTheCallersOtherCalls(t *testing.T) {
	limits := &Limits{Floor: Usage{Bytes: 1 << 30, Inodes: 1000}, UID: Usage{Bytes: 20 << 30, Inodes: 200000}, Box: Usage{Bytes: 80 << 30, Inodes: 800000}}
	for calls, want := range map[int]string{1: "your other call in progress 15.0 GiB", 3: "your 3 other calls in progress 15.0 GiB"} {
		use := &Use{Free: Usage{Bytes: 1 << 50, Inodes: 1 << 40}, Held: Usage{Bytes: 15 << 30, Inodes: 300}, Calls: calls, Incoming: Usage{Bytes: 6 << 30, Inodes: 50}}
		refused := Judge(use, limits, nil, ErrNoRoom)
		if refused == nil || !strings.Contains(refused.What, want) || !strings.Contains(refused.What, "this call 6.0 GiB") ||
			refused.Next != "wait for your calls in progress to end, then repeat" {
			t.Errorf("%d calls: %+v", calls, refused)
		}
	}
	use := &Use{Free: Usage{Bytes: 1 << 50, Inodes: 1 << 40}, Held: Usage{Bytes: 15 << 30, Inodes: 300}, Calls: 2, Incoming: Usage{Bytes: 4 << 30, Inodes: 50}}
	if refused := Judge(use, limits, nil, ErrNoRoom); refused != nil {
		t.Errorf("a call that fits beside two others was refused: %+v", refused)
	}
}

// #3010: a share full of the caller's own recordings in progress says so and names the way out: stop one. (It said "send less in
// one call (a smaller folder, or fewer --same-path folders)", the words of an upload.)
func TestARefusalByRecordingsSaysStopOne(t *testing.T) {
	limits := &Limits{Floor: Usage{Bytes: 1 << 30, Inodes: 1000}, UID: Usage{Bytes: 20 << 30, Inodes: 200000}, Box: Usage{Bytes: 80 << 30, Inodes: 800000}}
	use := &Use{Free: Usage{Bytes: 1 << 50, Inodes: 1 << 40}, Takes: Usage{Bytes: 18 << 30, Inodes: 100}, Incoming: Usage{Bytes: 3 << 30, Inodes: 50}}
	refused := Judge(use, limits, nil, ErrNoRoom)
	if refused == nil || !strings.Contains(refused.What, "20.0 GiB share") || !strings.Contains(refused.What, "recordings 18.0 GiB") ||
		!strings.Contains(refused.What, "this call 3.0 GiB") || refused.Next != TakesNext { // none of them is named here
		t.Fatalf("%+v", refused)
	}
}

// What the caller already has makes room, the oldest first, and only when that is enough; the rest is named with a command that works.
func TestYieldAndTheNamesInARefusal(t *testing.T) {
	limits := &Limits{Floor: Usage{Bytes: 1 << 30, Inodes: 1000}, UID: Usage{Bytes: 20 << 30, Inodes: 200000}, Box: Usage{Bytes: 80 << 30, Inodes: 800000}}
	day := time.Date(2026, 12, 22, 16, 0, 0, 0, time.UTC)
	held := []HeldTake{
		{Key: "a", Out: "/t/newer", Use: Usage{Bytes: 4 << 30, Inodes: 9}, Collected: day.Add(time.Hour)},
		{Key: "b", Out: "/t/older", Use: Usage{Bytes: 3 << 30, Inodes: 9}, Collected: day},
		{Key: "c", Out: "/t/it's mine", Device: "d1", Use: Usage{Bytes: 5 << 30, Inodes: 9}, Running: true},
		{Key: "d", Use: Usage{Bytes: 6 << 30, Inodes: 9}},
	}
	use := func(incoming uint64) *Use {
		return &Use{Free: Usage{Bytes: 1 << 40, Inodes: 1 << 40}, Installed: Usage{Bytes: 18 << 30, Inodes: 36}, Takes: Usage{Bytes: 18 << 30, Inodes: 36},
			Recordings: held, Incoming: Usage{Bytes: incoming << 30, Inodes: 9}}
	}
	for _, tc := range []struct {
		want     string
		incoming uint64
	}{{"", 2}, {"b", 4}, {"b a", 8}, {"", 10}} {
		u := use(tc.incoming)
		var gone []string
		for _, h := range u.Yield(limits) {
			gone = append(gone, h.Key)
		}
		refused := Judge(u, limits, nil, ErrNoRoom)
		if strings.Join(gone, " ") != tc.want || (refused != nil) != (tc.incoming == 10) {
			t.Errorf("a call of %d GiB let go %v, want %q; refused: %v", tc.incoming, gone, tc.want, refused)
		}
	}
	u := use(10)
	u.Yield(limits)
	u.Incoming.Bytes = 9<<30 + 1<<29
	refused := Judge(u, limits, nil, ErrNoRoom)
	if refused == nil || !strings.Contains(refused.What, `2 recordings hold room; the biggest: a recording 6.0 GiB, '/t/it'"'"'s mine' on device d1 5.0 GiB (still recording)`) ||
		!strings.HasPrefix(refused.Next, `frostline record --stop '/t/it'"'"'s mine' --device d1   (`) {
		t.Fatalf("%+v", refused)
	}
	u.Recordings[0].InCall = true // a foreground take cannot be stopped from outside: with nothing else to stop, it is waited for
	if refused = Judge(u, limits, nil, ErrNoRoom); refused == nil || refused.Next != "wait for your recordings in progress to end, then repeat" && !strings.Contains(refused.Next, "DIR") {
		t.Fatalf("%+v", refused)
	}
	u.Stopping = "c" // the one being stopped is neither named nor told to stop
	if refused = Judge(u, limits, nil, ErrNoRoom); refused == nil || strings.Contains(refused.Error(), "mine") {
		t.Fatalf("%+v", refused)
	}
}
