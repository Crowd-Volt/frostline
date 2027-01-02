package appmemory

import (
	"errors"
	"fmt"
	"reflect"
	"runtime"
	"slices"
	"strings"
	"testing"
)

// A page and its helper that hold each other, twice; a closure in them; a view given away, whose layer knows it; what iOS lost; and a block that was only on
// its way at the first look. Types: 1 Page, 2 Helper, 3 View, 4 CALayer, 5 UILabel, 6 the cache that holds a Thing (7).
const looked = `{"status":"ok","program":"Demo","blocks":900,"bytes":70000,"unread":0,"stood_ms":81.6,"cut":false,"weak":true,
"classes":{"1":["Demo.Page","Demo.debug.dylib",true,[["isa",0],["helper",16],["load",24]]],"2":["Demo.Helper","Demo.debug.dylib",true,[["page",16]]],
 "3":["Demo.View","Demo.debug.dylib",true,[["_layer",8]]],"4":["CALayer","QuartzCore",false,[["_attr",8]]],"5":["UILabel","UIKitCore",false,[]],
 "6":["__NSDictionaryM","CoreFoundation",false,[["storage",8]]],"7":["Demo.Thing","Demo.debug.dylib",true,[]],"8":["SwiftUI.Host<Demo.Page>","SwiftUI",false,[]]},
"held":[[5,400,40000],[7,2,64],[0,300,9000],[8,1,48]],
"lost":[[100,1,0,"",true],[50,2,0,"",true],[32,0,1,"Demo.debug.dylib",true],[100,1,0,"",true],[50,2,0,"",true],[300,3,0,"",true],[48,4,0,"",true],[64,5,0,"",true],[96,2,0,"",false]],
"holds":[[0,1,16,0],[1,0,16,0],[0,2,24,0],[3,4,16,0],[4,3,16,0],[5,6,8,0],[6,5,8,0]],
"made":{"ways":{"9":["Demo.Page.__allocating_init() -> Demo.Page","Demo.Feed.open(page: Swift.Int) -> ()","Demo.Feed.body.getter : some"],"4":["Demo.Cache.add() -> ()"]},"lost":[[0,9],[3,9],[5,4]],"own":[[7,4,2]],"full":false},
"rounds":{"7":[0,1,2],"1":[2,2,2],"2":[5,1,7]},
"who":{"7":[[[[6,8,40],[6,8,80]],["global","Demo.Cache.shared",0,"Demo.debug.dylib"]],[[[6,8,40]],["global","Demo.Cache.shared",0,"Demo.debug.dylib"]],[[],["stack","main",0,""]]]},"like":["Demo.ThingBox"]}`

func TestALossIsToldWithItsRingAndItsMaker(t *testing.T) {
	r, err := Read([]byte(looked))
	if err != nil {
		t.Fatal(err)
	}
	want := []Lost{
		{Type: "View", Count: 1, Bytes: 348, With: map[string]int{}, Made: []string{"Cache.add()"}},
		{Type: "Helper", Count: 2, Bytes: 332, Ring: []string{"Helper.page", "Page.helper"}, With: map[string]int{"Page": 2, "a closure": 1}},
	}
	if !reflect.DeepEqual(r.Lost, want) {
		t.Errorf("lost\n got %+v\nwant %+v", r.Lost, want)
	}
	if r.SystemLost != (Kind{"iOS", 1, 64}) || r.StoodMS != 81 {
		t.Errorf("iOS's own %+v, stood still %d ms", r.SystemLost, r.StoodMS)
	}
	if !slices.Equal(r.Own, []Kind{{"Thing", 2, 64}, {"Host<Page>", 1, 48}}) || !slices.Equal(r.Largest, []Kind{{"UILabel", 400, 40000}}) {
		t.Errorf("own %+v, largest %+v", r.Own, r.Largest)
	}
}

func TestWhatGrowsWithEveryRoundStays(t *testing.T) {
	r, err := Read([]byte(looked))
	if err != nil {
		t.Fatal(err)
	}
	if want := []Stayed{{Type: "Thing", Counts: []int64{0, 1, 2}, Made: []string{"Cache.add()"}}}; r.Rounds != 2 || !reflect.DeepEqual(r.Stayed, want) {
		t.Errorf("%d rounds, stayed %+v", r.Rounds, r.Stayed)
	}
}

func TestTheSameWaysToAHolderAreOne(t *testing.T) {
	r, err := Read([]byte(looked))
	if err != nil {
		t.Fatal(err)
	}
	want := []Holder{
		{Type: "Thing", By: []string{"__NSDictionaryM.storage"}, Begins: "the global Demo.Cache.shared in Demo.debug.dylib", Count: 2},
		{Type: "Thing", By: []string{}, Begins: "a variable on the stack of the main thread", Count: 1},
	}
	if !reflect.DeepEqual(r.Holders, want) || r.Like != nil {
		t.Errorf("holders %+v, like %q", r.Holders, r.Like)
	}
}

func TestWhatIsNoLookIsRefused(t *testing.T) {
	for _, raw := range []string{"", "[]", "{}", `{"classes":{},"lost":[],"holds":[[0,1,0,0]]}`, `{"classes":{"1":["a"]},"lost":[["x"]]}`} {
		if r, err := Read([]byte(raw)); !errors.Is(err, ErrNoLook) {
			t.Errorf("%q: %+v, %v", raw, r, err)
		}
	}
	if r, err := Read([]byte(`{"classes":{}}`)); err != nil || len(r.Lost) != 0 || len(r.Notes) != 1 {
		t.Errorf("an app with nothing: %+v, %v", r, err)
	}
}

// The answer comes from the app's process, which can write what it likes up to the 4 MB that are read of it. Without the limits some of these go
// on for minutes.
func TestAnAnswerThatNoObserverWroteCostsLittle(t *testing.T) {
	list := func(n int, one func(i int) string) string {
		all := make([]string, n)
		for i := range all {
			all[i] = one(i)
		}
		return "[" + strings.Join(all, ",") + "]"
	}
	same := func(text string) func(int) string { return func(int) string { return text } }
	answer := func(name, properties, lost, holds, more string) string {
		return `{"program":"Demo","weak":true,"classes":{"1":["` + name + `","Demo",true,` + properties + `]},"lost":` + lost + `,"holds":` + holds + more + `}`
	}
	block, none := same(`[9,1,0,"",true]`), same("")
	ring := func(n int) func(int) string {
		return func(i int) string { return fmt.Sprintf("[%d,%d,0,0]", i%n, (i+1+i/n)%n) }
	}
	for name, tc := range map[string]struct {
		raw string
		bad bool
	}{
		"a name of 1 MB at every block":       {raw: answer("Demo."+strings.Repeat("a", 1<<20), "[]", list(lostMost, block), list(holdsMost, ring(lostMost)), "")},
		"one place of 60,000 in each pointer": {raw: answer("Demo.A", list(60000, same(`["a",0]`)), list(lostMost, block), list(holdsMost, ring(lostMost)), "")},
		"every type in every round": {raw: answer("Demo.A", "[]", "[]", "[]", `,"made":{"ways":{"1":["Demo.a"]},"own":`+list(60000, same("[1,1,1]"))+`},"rounds":{`+
			strings.TrimPrefix(strings.TrimSuffix(list(60000, func(i int) string { return fmt.Sprintf(`"%d":[0,1,2]`, i) }), "]"), "[")+`}`)},
		"a way without end":              {raw: answer("Demo."+strings.Repeat("a", 500), "[]", "[]", "[]", `,"who":{"1":[[`+list(200000, same("[1,0,9]"))+`,["global","g",0,"Demo"]]]}`)},
		"more lost than are told":        {raw: answer("Demo.A", "[]", list(lostMost+1, block), "[]", ""), bad: true},
		"more pointers than are told":    {raw: answer("Demo.A", "[]", list(2, block), list(holdsMost+1, same("[0,1,0,0]")), ""), bad: true},
		"a pointer to a block not there": {raw: answer("Demo.A", "[]", list(2, block), "[[0,2,0,0]]", ""), bad: true},
		"a round without a count":        {raw: answer("Demo.A", "[]", list(0, none), "[]", `,"rounds":{"1":[]}`)},
	} {
		t.Run(name, func(t *testing.T) {
			if len(tc.raw) > 4<<20 {
				t.Fatalf("%d bytes are more than are read", len(tc.raw))
			}
			var before, after runtime.MemStats
			runtime.ReadMemStats(&before)
			_, err := Read([]byte(tc.raw))
			runtime.ReadMemStats(&after)
			if tc.bad != errors.Is(err, ErrNoLook) || !tc.bad && err != nil {
				t.Fatalf("error %v", err)
			}
			if room := after.TotalAlloc - before.TotalAlloc; room > 500<<20 {
				t.Errorf("it took %d MB in all", room>>20)
			}
		})
	}
}

// Whoever writes the app gives its types, properties and functions their names: none of them begins a line of its own or paints in a terminal.
func TestEveryNameStaysInItsLine(t *testing.T) {
	const bad = `\n\u001b[2J\u202e`
	raw := looked
	for _, name := range []string{"Demo.Page", "helper", "Demo.Cache.shared", "Demo.ThingBox", "Demo.Cache.add", "UILabel", "Demo.debug.dylib"} {
		raw = strings.ReplaceAll(raw, `"`+name, `"`+name+bad)
	}
	// once as it is, and once without the holder, so that the types that are alike are told
	for _, raw := range []string{raw, strings.Replace(raw, `"who":{"7"`, `"who":{},"nobody":{"7"`, 1)} {
		r, err := Read([]byte(raw))
		if err != nil {
			t.Fatal(err)
		}
		if said := fmt.Sprintf("%+v", *r); strings.ContainsAny(said, "\n\x1b\u202e") {
			t.Errorf("a name leaves its line: %q", said)
		}
	}
}
