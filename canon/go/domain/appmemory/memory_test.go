package appmemory

import (
	"errors"
	"reflect"
	"slices"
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
