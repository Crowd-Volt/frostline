package inputverbs_test

import (
	_ "embed"
	"encoding/json"
	"fmt"
	"testing"

	"frostline/domain/observe"
	"frostline/ports"
)

// testdata/stock_replies.json holds what the sealed 4.38.6 answered on a lab. Each Go reply has every key of it, with the same JSON
// type, and keeps its nested objects' keys.
//
//go:embed testdata/stock_replies.json
var stockReplies []byte

func kind(v any) string { return fmt.Sprintf("%T", v) }

// sameShape reports where got lacks a key of want or holds another type under it. Keys the screen decides (the effect's) are only
// compared by presence of the object.
func sameShape(path string, want, got map[string]any, problems *[]string) {
	for key, w := range want {
		g, present := got[key]
		if !present {
			*problems = append(*problems, path+key+" is missing")
			continue
		}
		if wm, isMap := w.(map[string]any); isMap {
			gm, ok := g.(map[string]any)
			if !ok {
				*problems = append(*problems, path+key+" is not an object")
				continue
			}
			if key != "effect" {
				sameShape(path+key+".", wm, gm, problems)
			}
			continue
		}
		if w != nil && g != nil && kind(w) != kind(g) {
			*problems = append(*problems, fmt.Sprintf("%s%s is %s, the stock reply's is %s", path, key, kind(g), kind(w)))
		}
	}
}

func TestEveryKeyOfTheStockRepliesIsAnsweredWithTheSameType(t *testing.T) {
	var document map[string]any
	if err := json.Unmarshal(stockReplies, &document); err != nil {
		t.Fatal(err)
	}
	stock := map[string]map[string]any{}
	for name, reply := range document {
		if object, ok := reply.(map[string]any); ok {
			stock[name] = object
		}
	}
	var problems []string
	b, screen := labelBox(t, []observe.Node{pt(1, "General", "SwiftUI.AccessibilityNode", 201, 319.3)})
	screen.hits = map[observe.NodeID]ports.Hit{1: {Hit: yes()}}
	sameShape("tap-label.", stock["tap-label"], b.run("a", "tap", "General").reply, &problems)
	g := gestureBox(t, pinch)
	sameShape("multitouch.", stock["multitouch"], g.run("m", "gesture", "multitouch", "/tmp/pinch.json").reply, &problems)
	l := newBox(t)
	sameShape("long-press.", stock["long-press"], l.run("p", "tap", "201", "258", "--hold-ms", "11000").reply, &problems)
	for _, p := range problems {
		t.Error(p)
	}
}
