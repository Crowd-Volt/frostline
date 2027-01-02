package cpuprofile

import (
	"errors"
	"runtime"
	"slices"
	"strings"
	"testing"
)

// The looks of an app whose main thread decodes (30 looks) and saves (10), a worker of the system's alone (20), a look that met a thread as
// it went to wait (5), and Frostline reading the screen (10). The main thread had 800 ms of CPU by Linux's count, the worker 200.
const looks = `{"status":"ok","ms":2000,"ticks":100,"looks":75,"missed":0,"spent_ms":10,
"functions":[["$main() -> ()",0],["Demo.Feed.decode(page: Swift.Int, into: inout Swift.Array<Demo.Post>) -> Swift.Bool",0],["Demo.Store.save() async throws -> ()",0],
 ["memmove",1],["CA::Render::draw",2],["mach_msg2_trap",3],["ax_tree_dump",4],["UIApplicationMain",5],["@objc Demo.Feed.decode() -> ()",0]],
"libraries":[["Demo.debug.dylib",true],["libsystem_platform.dylib",false],["QuartzCore",false],["libsystem_kernel.dylib",false],["LinuxUIObserver.dylib",false],["UIKitCore",false]],
"stacks":[[11,false,[3,1,8,7,0],30,[500,510,520,530]],[11,false,[2,7,0],10,[]],[12,false,[3,4],20,[]],[11,false,[5,7,0],5,[]],[11,false,[6,7,0],10,[]],[11,true,[5,2,7,0],6,[900,950,1000,1040]]],
"left_out":0,"threads":{"11":["main",800],"12":["",200],"13":["brief",100]},"main":"11","stalls":[[490,120],[880,200]],"full":false,"timed_out":false}`

func TestTheCPUTimeIsDividedAsTheLooksMetIt(t *testing.T) {
	r, err := Read([]byte(looks))
	if err != nil {
		t.Fatal(err)
	}
	// 1100 ms in all; 160 of the main thread's 800 are Frostline's reading (10 of its 50 looks at work), so the app had 940
	if r.CPUSeconds != .94 || r.FrostlineSeconds != .16 || r.Seconds != 2 || r.Looks != 60 {
		t.Errorf("seconds %v, cpu %v, frostline %v, looks %d", r.Seconds, r.CPUSeconds, r.FrostlineSeconds, r.Looks)
	}
	want := []Function{{Name: "Feed.decode(page:into:)", Library: "Demo.debug.dylib", Itself: 51.1, All: 51.1, Looks: 30}, {Name: "Store.save()", Library: "Demo.debug.dylib", Itself: 17, All: 17, Looks: 10}}
	if !slices.Equal(r.Functions, want) {
		t.Errorf("functions %+v", r.Functions)
	}
	if len(r.System) != 1 || r.System[0].Name != "QuartzCore" || r.System[0].Share != 21.3 {
		t.Errorf("system %+v", r.System)
	}
	if len(r.Threads) != 2 || r.Threads[0].Name != "main" || r.Threads[1].Name != "thread 12" {
		t.Errorf("threads %+v", r.Threads)
	}
	if !slices.ContainsFunc(r.Notes, func(n string) bool { return strings.Contains(n, "never met") }) {
		t.Errorf("a thread that was never met is not told: %q", r.Notes)
	}
}

func TestAStallNamesWhereTheMainThreadWasAndWhetherItWaited(t *testing.T) {
	r, err := Read([]byte(looks))
	if err != nil {
		t.Fatal(err)
	}
	if len(r.Stalls) != 2 {
		t.Fatalf("stalls %+v", r.Stalls)
	}
	if s := r.Stalls[0]; s.In != "Feed.decode(page:into:)" || s.Waits || s.MS != 120 {
		t.Errorf("the working one: %+v", s)
	}
	if s := r.Stalls[1]; s.In != "Store.save()" || !s.Waits || s.Stack[0] != "mach_msg2_trap" {
		t.Errorf("the waiting one: %+v", s)
	}
}

func TestTheFoldedChainsBeginAtTheThread(t *testing.T) {
	r, err := Read([]byte(looks))
	if err != nil {
		t.Fatal(err)
	}
	if text := string(r.Folded()); !strings.Contains(text, "main;$main();UIApplicationMain;Store.save() 160\n") || strings.Contains(text, "ax_tree_dump") {
		t.Errorf("folded:\n%s", text)
	}
}

func TestWhatIsNoProfileIsRefused(t *testing.T) {
	for _, raw := range []string{"", "[]", `{"stacks":[[1,false,[7],1,[]]]}`, `{"functions":[["a"]]}x`} {
		if r, err := Read([]byte(raw)); raw != `{"functions":[["a"]]}x` && !errors.Is(err, ErrNoLooks) {
			t.Errorf("%q: %+v, %v", raw, r, err)
		}
	}
	if r, err := Read([]byte(`{}`)); err != nil || r.Looks != 0 || len(r.Notes) == 0 {
		t.Errorf("a profile of nothing: %+v, %v", r, err)
	}
}

func TestSwiftNamesAreWrittenAsTheirAuthorWrites(t *testing.T) {
	for name, want := range map[string]string{
		"Demo.Feed.decode(page: Swift.Int, into: inout Swift.Array<Demo.Post>) -> Swift.Bool":                      "Feed.decode(page:into:)",
		"closure #1 (Swift.Int) -> () in Demo.Feed.body.getter : some":                                             "closure 1 in Feed.body",
		"static Demo.App.$main() -> ()":                                                                            "static App.$main()",
		"(load in _0123456789ABCDEF0123456789ABCDEF)(from: Foundation.URL) async throws -> ()":                     "load(from:)",
		"Demo.Box<Swift.Int>.put(_: A) -> ()":                                                                      "Box.put(_:)",
		"Demo.run(_: (Swift.Int, Swift.Int) -> (), then: () -> ()) -> ()":                                          "run(_:then:)",
		"reabstraction thunk helper from @escaping @callee_guaranteed () -> () to @escaping @callee_guaranteed ()": glue,
		"-[DemoCell prepareForReuse]":                                                                              "-[DemoCell prepareForReuse]",
		"std::vector<int>::push_back(int&&)":                                                                       "std::vector<int>::push_back(int&&)",
		"(extension in Demo):Swift.Array.chunk(by: Swift.Int) -> Swift.Array<Swift.Array<A>>":                      "Array.chunk(by:)",
		"main": "main",
	} {
		if got := Short(name, "Demo"); got != want {
			t.Errorf("%s\n got %s\nwant %s", name, got, want)
		}
	}
}

func TestThreadsThatCameAndWentAreTold(t *testing.T) {
	r, err := Read([]byte(strings.Replace(looks, `"ms":2000`, `"ms":2000,"cpu_ms":2200`, 1)))
	if err != nil {
		t.Fatal(err)
	}
	// 1100 ms more than the counted threads had: the app had 2040 without Frostline's reading, and 1200 of them were never met
	if r.CPUSeconds != 2.04 || !slices.ContainsFunc(r.Notes, func(n string) bool { return strings.Contains(n, "58.8 %") && strings.Contains(n, "never met") }) {
		t.Errorf("cpu %v, %q", r.CPUSeconds, r.Notes)
	}
}

func TestANameStaysInItsLine(t *testing.T) {
	r, err := Read([]byte(strings.NewReplacer("UIApplicationMain", `a\nmain;evil 999\u001b[2J\u202e`, `"12":["",200]`, `"12":["w\r\nx",200]`, `"QuartzCore"`, `"Quartz\u0007Core"`).Replace(looks)))
	if err != nil {
		t.Fatal(err)
	}
	said := string(r.Folded()) + r.System[0].Name + r.Threads[1].Name
	for _, bad := range []string{"\r", "\x1b", "\a", "\u202e", "\nmain,evil"} {
		if strings.Contains(said, bad) {
			t.Errorf("%q got through: %q", bad, said)
		}
	}
	if !strings.Contains(said, "a main,evil 999 [2J ;") || r.Threads[1].Name != "w  x" {
		t.Errorf("the rest of the names: %q", said)
	}
}

// The answer comes from the app's process, which can write what it likes up to the 4 MB that are read of it. Without the limits
// the first of these goes on for minutes.
func TestAnAnswerThatNoSamplerWroteCostsLittle(t *testing.T) {
	frames := strings.TrimSuffix(strings.Repeat("0,", deepMost), ",")
	answer := func(name string, functions, stacks, stalls, times int, count string) string {
		one := `[11,false,[` + frames + `],` + count + `,[` + strings.TrimSuffix(strings.Repeat("5,", times), ",") + `]],`
		return `{"ms":2000,"functions":[` + strings.TrimSuffix(strings.Repeat(`["`+name+`",0],`, functions), ",") + `],"libraries":[["Demo",true]],"stacks":[` +
			strings.TrimSuffix(strings.Repeat(one, stacks), ",") + `],"threads":{"11":["main",800]},"main":"11","stalls":[` +
			strings.TrimSuffix(strings.Repeat("[0,100],", stalls), ",") + `]}`
	}
	for name, tc := range map[string]struct {
		raw string
		bad bool
	}{
		"a name of 1 MB in every line": {raw: answer(strings.Repeat("a", 1<<20), 1, 5000, 0, 0, "1")},
		"brackets in brackets":         {raw: answer("f"+strings.Repeat("<a", 1<<18)+strings.Repeat(">(", 1<<18), 1, 1, 0, 0, "1")},
		"every look in every stall":    {raw: answer(strings.Repeat("f", 400), 1, 1000, stallsMost, 50, "1")},
		"more stalls than are kept":    {raw: answer("f", 1, 1, stallsMost+1, 1, "1"), bad: true},
		"more stacks than are kept":    {raw: answer("f", 1, stacksMost+1, 0, 0, "1"), bad: true},
		"more functions than any app":  {raw: answer("f", functionsMost+1, 1, 0, 0, "1"), bad: true},
		"looks that never were":        {raw: answer("f", 1, 1, 0, 0, "0"), bad: true},
		"a look less than none":        {raw: answer("f", 1, 1, 0, 0, "-1"), bad: true},
		"every time there is":          {raw: answer("f", 1, 1, stallsMost, timesMost, "1")},
		"more times than looks":        {raw: answer("f", 1, 1, stallsMost, timesMost+1, "1"), bad: true},
		"time without end":             {raw: strings.Replace(answer("f", 1, 1, 0, 0, "1"), "800", "1e308", 1), bad: true},
	} {
		t.Run(name, func(t *testing.T) {
			if len(tc.raw) > 4<<20 {
				t.Fatalf("%d bytes are more than are read", len(tc.raw))
			}
			var before, after runtime.MemStats
			runtime.ReadMemStats(&before)
			r, err := Read([]byte(tc.raw))
			runtime.ReadMemStats(&after)
			if tc.bad != errors.Is(err, ErrNoLooks) || !tc.bad && err != nil {
				t.Fatalf("error %v", err)
			}
			if r != nil && len(r.Folded()) > 2*foldedMost {
				t.Errorf("%d bytes of lines", len(r.Folded()))
			}
			if room := after.TotalAlloc - before.TotalAlloc; room > 400<<20 {
				t.Errorf("it took %d MB", room>>20)
			}
		})
	}
}

// An app that works on other threads only: 60 looks in a queue's block, 30 in a queue's function, 10 in a thread of its own. Frostline counts
// such work for `tap` and so stands under each of them, as read out of a built library: the names are those of the symbols there.
const workers = `{"status":"ok","ms":2000,"ticks":100,"looks":100,"missed":0,"spent_ms":10,
"functions":[["Demo.Feed.decode() -> ()",0],["Demo.Store.pack() -> ()",0],["Demo.Net.poll() -> ()",0],["memmove",1],
 ["__fl_press_counted_block_block_invoke",2],["fl_press_work",2],["fl_press_thread",2],["_dispatch_client_callout",3],["_pthread_start",4],["ax_tree_dump",2]],
"libraries":[["Demo.debug.dylib",true],["libsystem_platform.dylib",false],["LinuxUIObserver.dylib",false],["libdispatch.dylib",false],["libsystem_pthread.dylib",false]],
"stacks":[[12,false,[3,0,4,7],60,[]],[13,false,[1,5,7],30,[]],[14,false,[2,6,8],10,[]]],
"left_out":0,"threads":{"11":["main",0],"12":["",600],"13":["",300],"14":["",100]},"main":"11","stalls":[],"full":false,"timed_out":false}`

func TestTheWorkOfTheAppsOtherThreadsIsTheApps(t *testing.T) {
	r, err := Read([]byte(workers))
	if err != nil {
		t.Fatal(err)
	}
	if r.CPUSeconds != 1 || r.FrostlineSeconds != 0 || len(r.Notes) != 0 {
		t.Errorf("cpu %v, frostline %v, notes %q", r.CPUSeconds, r.FrostlineSeconds, r.Notes)
	}
	want := []Function{
		{Name: "Feed.decode()", Library: "Demo.debug.dylib", Itself: 60, All: 60, Looks: 60},
		{Name: "Store.pack()", Library: "Demo.debug.dylib", Itself: 30, All: 30, Looks: 30},
		{Name: "Net.poll()", Library: "Demo.debug.dylib", Itself: 10, All: 10, Looks: 10},
	}
	if !slices.Equal(r.Functions, want) {
		t.Errorf("functions %+v", r.Functions)
	}
	if text := string(r.Folded()); text != "thread 12;_dispatch_client_callout;Feed.decode();memmove 600\nthread 13;_dispatch_client_callout;Store.pack() 300\nthread 14;_pthread_start;Net.poll() 100\n" {
		t.Errorf("folded:\n%s", text)
	}
}

func TestFrostlinesReadingInsideTheAppsWorkStaysFrostlines(t *testing.T) {
	r, err := Read([]byte(strings.Replace(workers, "[3,0,4,7],60", "[3,9,4,7],60", 1)))
	if err != nil {
		t.Fatal(err)
	}
	if r.CPUSeconds != .4 || r.FrostlineSeconds != .6 {
		t.Errorf("cpu %v, frostline %v", r.CPUSeconds, r.FrostlineSeconds)
	}
	if !slices.ContainsFunc(r.Notes, func(n string) bool { return strings.Contains(n, "60 %") && strings.Contains(n, "frostline_seconds") }) {
		t.Errorf("a large part that no number has is not told: %q", r.Notes)
	}
}
