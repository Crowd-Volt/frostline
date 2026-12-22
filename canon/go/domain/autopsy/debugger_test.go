package autopsy

import "testing"

// Has and Len of no object at all are those of an empty one: a record that was never written has no key.
func TestAnObjectSaysWhichKeysItHas(t *testing.T) {
	t.Parallel()
	o := NewObj("state", "ended", "note", nil)
	if !o.Has("state") || !o.Has("note") || o.Has("run") || o.Len() != 2 {
		t.Fatalf("has state %v, note %v, run %v, %d keys", o.Has("state"), o.Has("note"), o.Has("run"), o.Len())
	}
	if none := (*Obj)(nil); none.Has("state") || none.Len() != 0 {
		t.Fatal("no object has a key")
	}
}

// An address is named by the region that holds it, the first region of the map as much as the last; the end of a region is outside it.
func TestAnAddressIsNamedByAnyRegionThatHoldsIt(t *testing.T) {
	t.Parallel()
	syms := newSymbolTable()
	syms.maps = []mapRegion{{image: "First", hasImage: true, lo: 0x1000, hi: 0x2000, base: 0x1000}, {image: "Last", hasImage: true, lo: 0x5000, hi: 0x6000, base: 0x4000}}
	for addr, want := range map[uint64]struct {
		image  value
		offset value
	}{0x1010: {"First", "0x10"}, 0x5010: {"Last", "0x1010"}, 0x2000: {nil, nil}, 0x10: {nil, nil}} {
		if got := syms.symbolize(addr); got.Get("image") != want.image || got.Get("offset") != want.offset {
			t.Errorf("0x%x: %s", addr, marshal(got))
		}
	}
}

// A saved gdb backtrace is a crash with its frames, whether or not the signal's own line was saved with it; the same words in an
// ordinary log are none.
func TestASavedGdbBacktraceIsACrashWithItsFrames(t *testing.T) {
	t.Parallel()
	lines := []string{"Program received signal SIGSEGV, Segmentation fault.", "#0  0x00007f12 in draw_row (row=3) at rows.c:41",
		"#1  main () from /usr/lib/libdemo.dylib"}
	read := func(file string, lines []string) *evidence {
		e, st := &evidence{}, &scanState{}
		for i, line := range lines {
			e.traceLine(st, line, file, i+1, file, "")
		}
		return e
	}
	for name, c := range map[string]struct {
		file   string
		signal string
		lines  []string
	}{"with its signal": {"notes.txt", "SIGSEGV", lines}, "frames alone, .gdb": {"app.gdb", "", lines[1:]}, "frames alone, .bt": {"app.bt", "", lines[1:]}} {
		e := read(c.file, c.lines)
		if len(e.traces) != 1 || len(e.traces[0].frames) != 2 || e.traces[0].kind != "crash" || e.traces[0].signal.Str("name") != c.signal {
			t.Fatalf("%s: %+v", name, e.traces)
		}
		first, _ := e.traces[0].frames[0].(*Obj)
		second, _ := e.traces[0].frames[1].(*Obj)
		if first.Str("symbol") != "draw_row" || first.Str("address") != "0x00007f12" || second.Str("symbol") != "main" || second.Str("image") != "libdemo.dylib" {
			t.Errorf("%s: frames %s %s", name, marshal(first), marshal(second))
		}
	}
	if e := read("stderr.log", lines[1:]); len(e.traces) != 0 {
		t.Errorf("a log line that looks like a frame is a crash: %+v", e.traces[0])
	}
}
