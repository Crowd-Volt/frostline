package room

import (
	"strings"
	"testing"
)

const (
	capMB     = 3840
	capFrames = 50_000
)

// A take is held at what its call can write: --max-mb, else its seconds at its frame rate, and at the cap when the call does not bound it.
func TestSizeTake(t *testing.T) {
	atCap := Take{MB: capMB, Frames: capFrames}
	nativeAtCap := Take{MB: capMB, Frames: capFrames, BesideMB: capMB}
	for name, tc := range map[string]struct {
		want func(Take) bool
		ask  TakeAsk
	}{
		"nothing is asked":         {func(got Take) bool { return got == atCap }, TakeAsk{}}, // no seconds: unreadable or none
		"ten seconds at default":   {func(got Take) bool { return got.MB > 64 && got.MB < 2000 && got.Frames > 1200 && got.Frames < 1400 }, TakeAsk{Seconds: 10}},
		"fps and seconds":          {func(got Take) bool { return got.MB < 1500 && got.Frames < 400 }, TakeAsk{Seconds: 60, FPS: 5}},
		"native frames are bigger": {func(got Take) bool { return got.MB == capMB && got.Frames < 1400 }, TakeAsk{Seconds: 10, Native: true}},
		"max-mb":                   {func(got Take) bool { return got == Take{MB: 100, Frames: capFrames} }, TakeAsk{MaxMB: 100, Seconds: 1200}},
		"max-mb and seconds":       {func(got Take) bool { return got.MB == 512 && got.Frames > 25*120 && got.Frames < 3300 }, TakeAsk{MaxMB: 512, Seconds: 25}},
		"max-mb and the layers":    {func(got Take) bool { return got.MB == 512+64 }, TakeAsk{MaxMB: 512, Seconds: 25, Layers: true}},
		"max-mb, no length":        {func(got Take) bool { return got.MB == 512 && got.Frames == capFrames }, TakeAsk{MaxMB: 512, Native: true, NoLength: true}},
		"layers stay in the cap":   {func(got Take) bool { return got == atCap }, TakeAsk{MaxMB: capMB, Seconds: 1200, Layers: true}},
		"max-mb under the floor":   {func(got Take) bool { return got.MB == 64 }, TakeAsk{MaxMB: 1}},
		"max-mb over the cap":      {func(got Take) bool { return got == atCap }, TakeAsk{MaxMB: 1 << 30}},
		"a native take no length":  {func(got Take) bool { return got == nativeAtCap }, TakeAsk{Native: true, NoLength: true}},
		"a native take's raw copy": {func(got Take) bool { return got.MB == 100 && got.BesideMB == 100 }, TakeAsk{MaxMB: 100, Native: true}},
		"a cropped take's copy":    {func(got Take) bool { return got.MB == 164 && got.BesideMB == 164 }, TakeAsk{MaxMB: 100, Crop: true, Layers: true}},
		"native and cropped":       {func(got Take) bool { return got.MB == 100 && got.BesideMB == 200 }, TakeAsk{MaxMB: 100, Native: true, Crop: true}},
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
			refused.Step.Said("").Hint != "wait for your calls in progress to end, then repeat" {
			t.Errorf("%d calls: %+v", calls, refused)
		}
	}
	use := &Use{Free: Usage{Bytes: 1 << 50, Inodes: 1 << 40}, Held: Usage{Bytes: 15 << 30, Inodes: 300}, Calls: 2, Incoming: Usage{Bytes: 4 << 30, Inodes: 50}}
	if refused := Judge(use, limits, nil, ErrNoRoom); refused != nil {
		t.Errorf("a call that fits beside two others was refused: %+v", refused)
	}
}

// #3010: a share full of the caller's own recordings in progress says so, with a way out a recording has. (It said "send less in
// one call (a smaller folder, or fewer --same-path folders)", the words of an upload.)
func TestARefusalByRecordingsSaysSo(t *testing.T) {
	limits := &Limits{Floor: Usage{Bytes: 1 << 30, Inodes: 1000}, UID: Usage{Bytes: 20 << 30, Inodes: 200000}, Box: Usage{Bytes: 80 << 30, Inodes: 800000}}
	use := &Use{Free: Usage{Bytes: 1 << 50, Inodes: 1 << 40}, Takes: Usage{Bytes: 18 << 30, Inodes: 100}, Incoming: Usage{Bytes: 3 << 30, Inodes: 50}}
	refused := Judge(use, limits, nil, ErrNoRoom)
	if refused == nil || !strings.Contains(refused.What, "20.0 GiB share") || !strings.Contains(refused.What, "recordings 18.0 GiB") ||
		!strings.Contains(refused.What, "this call 3.0 GiB") || refused.Step.Said("").Hint != "wait for your recordings in progress to end, then repeat" { // none of them can be stopped by a name here
		t.Fatalf("%+v", refused)
	}
}

// The way out is what frees the most: a stop gives back what its take did not write, less the archive it keeps, and only a take that
// records and has a name can be stopped; the takes that ended go with their device's next start, all of its last session.
func TestTheWayOutOfAShareFullOfRecordings(t *testing.T) {
	const gb = 1 << 30
	limits := &Limits{Floor: Usage{Bytes: gb, Inodes: 1000}, UID: Usage{Bytes: 20 * gb, Inodes: 200000}, Box: Usage{Bytes: 80 * gb, Inodes: 800000}}
	take := func(out, device string, wrote, coming uint64) HeldTake {
		more := Usage{Bytes: coming * gb}
		if coming > 0 {
			more.Inodes = 9
		}
		return HeldTake{Out: out, Device: device, Use: Usage{Bytes: wrote * gb, Inodes: 9}.Plus(more), Coming: more}
	}
	const wait = "wait for your recordings in progress to end, then repeat"
	for name, tc := range map[string]struct {
		next, hint, named string
		held              []HeldTake
		removes           bool
	}{
		"a running take, its name quoted": {"frostline --device d1 record --stop '/t/it'\"'\"'s mine'", "it ends the recording, hands it to you and frees about 5.0 GiB",
			"Recordings that hold room: 2; the biggest: a recording on device d2 9.0 GiB (still recording), '/t/it'\"'\"'s mine' on device d1 7.0 GiB (still recording)",
			[]HeldTake{take("/t/it's mine", "d1", 1, 6), take("", "d2", 0, 9)}, false},
		"the takes of one device together": {"frostline device list", "device d3 removes the recordings of its last session and frees 8.0 GiB", "/t/a on device d3 4.0 GiB, /t/b on device d3 4.0 GiB",
			[]HeldTake{take("/t/running", "d1", 1, 6), take("/t/a", "d3", 4, 0), take("/t/b", "d3", 4, 0), take("/t/c", "d4", 3, 0)}, true},
		"the default device":             {"frostline device list", "your default device removes the recordings of its last session and frees 16.0 GiB", "/t/a 16.0 GiB", []HeldTake{take("/t/a", "", 16, 0)}, true},
		"a stop that would free nothing": {"", wait, "/t/half 16.0 GiB (still recording)", []HeldTake{take("/t/half", "", 9, 7)}, false},
		"a take no stop reaches":         {"", wait, "a recording 16.0 GiB (still recording)", []HeldTake{take("", "", 1, 15)}, false},
	} {
		use := &Use{Free: Usage{Bytes: 1 << 40, Inodes: 1 << 40}, Recordings: tc.held, Incoming: Usage{Bytes: 10 * gb, Inodes: 9}}
		for _, h := range tc.held {
			use.Takes = use.Takes.Plus(h.Use)
		}
		refused := Judge(use, limits, nil, ErrNoRoom)
		if refused == nil || !strings.Contains(refused.What, tc.named) || refused.Removes != tc.removes {
			t.Errorf("%s: %+v", name, refused)
			continue
		}
		if said := refused.Step.Said("d9"); said.Next != tc.next || !strings.Contains(said.Hint, tc.hint) {
			t.Errorf("%s: %+v", name, said)
		}
	}
}

// A disk that is too full: how much is missing, and the step of whoever can take it. On a box of several accounts an admin does.
func TestAFullDiskSaysHowMuchIsMissingAndWhoMakesTheRoom(t *testing.T) {
	const gb = 1 << 30
	limits := &Limits{Floor: Usage{Bytes: 10 * gb, Inodes: 50}, UID: Usage{Bytes: 20 * gb, Inodes: 99}, Box: Usage{Bytes: 20 * gb, Inodes: 99}}
	use := &Use{Free: Usage{Bytes: 8 * gb, Inodes: 99}, Peak: Usage{Bytes: gb}, Incoming: Usage{Bytes: gb / 2, Inodes: 9}}
	refused := Judge(use, limits, nil, ErrNoRoom)
	// 11.5 GiB are 12.35 GB, so to 14 GB, and 5.4 GB more than the 8.6 that are free
	const said = "the box is short of disk: 8.6 GB is free, this call and the others in progress need 1.6 GB and 10.7 GB must stay free after them, " +
		"so 5.4 GB more has to be free"
	if refused == nil || refused.What != said || refused.Step.Said("d9").Next != "frostline gc --free-to 14" || refused.Free != 8*gb || refused.Want != 11*gb+gb/2 || refused.Admin {
		t.Fatalf("alone on the box: %+v", refused)
	}
	limits.Team = true
	admin := AdminDisk().Said("").Hint
	if refused = Judge(use, limits, nil, ErrNoRoom); refused == nil || refused.What != said || refused.Step.Said("").Next != "" || refused.Step.Said("").Hint != admin ||
		refused.Want != 11*gb+gb/2 || !refused.Admin {
		t.Fatalf("on a team box: %+v", refused)
	}
	use.Free = Usage{Bytes: 100 * gb, Inodes: 55}
	if refused = Judge(use, limits, nil, ErrNoRoom); refused == nil || refused.Step.Said("").Hint != admin {
		t.Fatalf("no inodes on a team box: %+v", refused)
	}
	limits.Team = false
	if refused = Judge(use, limits, nil, ErrNoRoom); refused == nil || refused.Step.Said("").Next != "frostline gc" || strings.Contains(refused.Step.Said("").Hint, "admin") || refused.Want != 0 {
		t.Fatalf("no inodes, alone: %+v", refused)
	}
}

// What a call may write outside its folder stands against the volume's floor, and against no share.
func TestTheCopyOutsideATakesFolderIsJudgedByTheFloorAlone(t *testing.T) {
	const gb = 1 << 30
	limits := &Limits{Floor: Usage{Bytes: 10 * gb}, UID: Usage{Bytes: 20 * gb, Inodes: 99}, Box: Usage{Bytes: 20 * gb, Inodes: 99}}
	use := &Use{Free: Usage{Bytes: 40 * gb, Inodes: 99}, Peak: Usage{Bytes: 8 * gb, Beside: 8 * gb}, Takes: Usage{Bytes: 8 * gb, Beside: 8 * gb},
		Incoming: Usage{Bytes: 7 * gb, Beside: 7 * gb}}
	if refused := Judge(use, limits, nil, ErrNoRoom); refused != nil {
		t.Fatalf("30 GiB above the floor and 15 of a 20 GiB share: %v", refused)
	}
	use.Free.Bytes--
	if refused := Judge(use, limits, nil, ErrNoRoom); refused == nil || !strings.Contains(refused.What, "the box is short of disk") {
		t.Fatalf("a byte short of the floor: %v", refused)
	}
}
