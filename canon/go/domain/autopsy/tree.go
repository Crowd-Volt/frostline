package autopsy

import (
	"math"
	"math/big"
	"strings"
)

// isSecure is _is_secure: a node that holds a password or other secret text.
func isSecure(n *Obj) bool {
	for _, k := range []string{"secure", "isSecure", "secureTextEntry"} {
		switch v := n.Get(k).(type) {
		case bool:
			if v {
				return true
			}
		case string:
			if v == "True" || v == "true" {
				return true
			}
		}
	}
	return false
}

// nodeFrame is _node_frame: a four-number frame as a list, nil when the node has none.
func nodeFrame(n *Obj) value {
	f := firstTruthy(n.Get("frame"), n.Get("f"), n.Get("rect"))
	switch f := f.(type) {
	case []value:
		if len(f) != 4 {
			return nil
		}
		for _, v := range f {
			switch x := v.(type) {
			case int64, *big.Int:
			case float64:
				if math.IsNaN(x) || math.IsInf(x, 0) {
					return nil
				}
			default:
				return nil
			}
		}
		return f
	case *Obj:
		for _, keys := range [][]string{{"x", "y", "w", "h"}, {"x", "y", "width", "height"}} {
			ok := true
			for _, k := range keys {
				ok = ok && f.Has(k)
			}
			if ok {
				return nodeFrame(NewObj("frame", []value{f.Get(keys[0]), f.Get(keys[1]), f.Get(keys[2]), f.Get(keys[3])}))
			}
		}
	}
	return nil
}

// redactTree removes the content of secure nodes, and scrubs every string, before a summary or an excerpt can use it. It is false when
// the time ran out.
func redactTree(root value, s scrubber, b *Budget) bool {
	pending := []value{root}
	for len(pending) > 0 {
		if !b.TimeLeft() {
			return false
		}
		node := pending[len(pending)-1]
		pending = pending[:len(pending)-1]
		switch n := node.(type) {
		case []value:
			pending = append(pending, n...)
		case *Obj:
			if isSecure(n) {
				keep := NewObj()
				for _, k := range []string{"id", "type"} {
					if v, ok := n.Get(k).(string); ok {
						keep.Set(k, v)
					}
				}
				for _, k := range []string{"focused", "hasFocus", "isFocused", "firstResponder", "isFirstResponder"} {
					if n.Get(k) == true {
						keep.Set(k, true)
					}
				}
				if frame := nodeFrame(n); frame != nil {
					keep.Set("frame", frame)
				}
				n.Clear()
				n.Update(keep)
				n.Set("secure", true).Set("value", "<redacted>").Set("label", "<redacted>")
			}
			for _, k := range n.keys {
				if str, ok := n.m[k].(string); ok {
					n.m[k] = s.text(str, 200)
				} else {
					pending = append(pending, n.m[k])
				}
			}
		}
	}
	return true
}

type flatNode struct {
	n     *Obj
	depth int
}

// summarizeTree is _summarize_ui_tree: the focused element, the alerts and sheets, the top of the hierarchy. nil when the time ran out.
func summarizeTree(tree value, source string, s scrubber, b *Budget) *Obj {
	if !redactTree(tree, s, b) {
		return nil
	}
	var flat []flatNode
	var flatten func(node value, depth int)
	flatten = func(node value, depth int) {
		if !b.TimeLeft() {
			return
		}
		switch n := node.(type) {
		case []value:
			for _, x := range n {
				flatten(x, depth)
			}
		case *Obj:
			flat = append(flat, flatNode{n, depth})
			for _, k := range []string{"children", "subviews", "elements"} {
				if ch, ok := n.Get(k).([]value); ok {
					for _, x := range ch {
						flatten(x, depth+1)
					}
				}
			}
		}
	}
	switch t := tree.(type) {
	case *Obj:
		if nodes, ok := t.Get("nodes").([]value); ok {
			flatten(nodes, 0)
		} else {
			flatten(t, 0)
		}
	case []value:
		flatten(t, 0)
	}

	var focused value
	alerts := []value{}
	topViews := []value{}
	for _, fn := range flat {
		if !b.TimeLeft() {
			break
		}
		n, depth := fn.n, fn.depth
		ntype := pyStrip(pyStr(firstTruthy(n.Get("type"), n.Get("role"), n.Get("cls"), n.Get("class"), "")))
		label := s.str(firstTruthy(n.Get("label"), n.Get("title"), n.Get("text")), 140)
		nid := s.str(firstTruthy(n.Get("id"), n.Get("identifier"), n.Get("testID")), 100)
		var val value
		if n.Get("value") != nil {
			val = s.str(n.Get("value"), 100)
		}
		secure := isSecure(n)
		frame := nodeFrame(n)

		traits := firstTruthy(n.Get("traits"), []value{})
		var traitsS string
		if list, ok := traits.([]value); ok {
			parts := make([]string, len(list))
			for i, t := range list {
				parts[i] = strings.ToLower(pyStr(t))
			}
			traitsS = strings.Join(parts, " ")
		} else {
			traitsS = strings.ToLower(pyStr(traits))
		}
		isFocused := strings.Contains(traitsS, "focused") || strings.Contains(traitsS, "editing")
		for _, k := range []string{"focused", "hasFocus", "isFocused", "firstResponder", "isFirstResponder"} {
			isFocused = isFocused || truthy(n.Get(k))
		}
		if focused == nil && isFocused {
			var typeV value
			if ntype != "" {
				typeV = ntype
			}
			shown := val
			if secure && val != nil && val != "<redacted>" {
				shown = "<redacted>"
			}
			focused = NewObj("type", typeV, "label", label, "id", nid, "value", shown, "frame", frame, "secure", secure)
		}

		low := strings.ToLower(ntype)
		isAlert := systemAlertTypes[low] || strings.Contains(low, "alert") || strings.Contains(low, "sheet") ||
			truthy(n.Get("systemAlert")) || truthy(n.Get("isAlert"))
		if isAlert && len(alerts) < alertsCap {
			btns := []value{}
			if raw, ok := firstTruthy(n.Get("buttons"), []value{}).([]value); ok {
				for _, x := range first(raw, 8) {
					lab := x
					if o, isObj := x.(*Obj); isObj {
						lab = o.Get("label")
					}
					btns = append(btns, s.str(lab, 80))
				}
			}
			if len(btns) == 0 {
				if children, ok := n.Get("children").([]value); ok {
					for _, c := range first(children, 64) {
						ch, isObj := c.(*Obj)
						if !isObj {
							continue
						}
						if truthy(ch.Get("button")) || strings.Contains(strings.ToLower(pyStr(firstTruthy(ch.Get("type"), ch.Get("role"), ""))), "button") {
							if bl := s.str(firstTruthy(ch.Get("label"), ch.Get("title"), ch.Get("text")), 80); truthy(bl) {
								btns = append(btns, bl)
							}
						}
					}
				}
			}
			shown := []value{}
			for _, bt := range btns {
				if truthy(bt) {
					shown = append(shown, bt)
				}
			}
			kind := "alert"
			if strings.Contains(low, "sheet") {
				kind = "sheet"
			}
			alerts = append(alerts, NewObj("type", kind, "title", s.str(firstTruthy(n.Get("title"), label), 140),
				"message", s.str(firstTruthy(n.Get("message"), n.Get("body")), 200), "buttons", first(shown, 8), "frame", frame))
		}

		if depth <= 1 && len(topViews) < topViewsCap {
			ch := firstTruthy(n.Get("children"), n.Get("subviews"), n.Get("elements"))
			typeName := ntype
			if typeName == "" {
				typeName = "view"
			}
			row := NewObj("type", typeName, "label", label, "id", nid, "frame", frame)
			if list, ok := ch.([]value); ok {
				row.Set("child_count", int64(len(list)))
			}
			if n.Get("button") == true {
				row.Set("button", true)
			}
			topViews = append(topViews, row)
		}
	}

	if t, ok := tree.(*Obj); ok {
		if list, ok := t.Get("alerts").([]value); ok {
			for _, al := range list {
				if len(alerts) >= alertsCap {
					break
				}
				switch a := al.(type) {
				case *Obj:
					buttons := []value{}
					if bl, ok := a.Get("buttons").([]value); ok {
						for _, x := range first(bl, 8) {
							buttons = append(buttons, s.str(x, 80))
						}
					}
					alerts = append(alerts, NewObj("type", pyStr(firstTruthy(a.Get("type"), "alert")), "title", s.str(firstTruthy(a.Get("title"), a.Get("label")), 140),
						"message", s.str(a.Get("message"), 200), "buttons", buttons, "frame", nodeFrame(a)))
				case string:
					alerts = append(alerts, NewObj("type", "alert", "title", s.str(a, 140), "message", nil, "buttons", []value{}, "frame", nil))
				}
			}
		}
	}

	return NewObj("available", len(flat) > 0 || len(alerts) > 0, "tree_source", source, "focused_element", focused,
		"visible_alerts", alerts, "top_level_views", topViews, "node_count", int64(len(flat)))
}
