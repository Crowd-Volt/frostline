package agentdevice

import (
	"context"
	"slices"
	"strconv"
	"strings"
	"time"
)

// alert is the alert on the screen: one of iOS's own (a permission prompt) or one the app shows.
type alert struct {
	title   string
	message string
	buttons []string
}

func (al *alert) wire() map[string]any {
	return map[string]any{"title": al.title, "message": al.message, "buttons": al.buttons, "platform": "ios"}
}

// said is the alert in words, for a client that prints a message.
func (al *alert) said() string {
	lines := []string{}
	for _, line := range []string{al.title, al.message} {
		if line != "" {
			lines = append(lines, line)
		}
	}
	return strings.Join(append(lines, "Buttons: "+strings.Join(al.buttons, ", ")), "\n")
}

// alertNow reads the screen and the alert on it, nil when there is none. The core names one of iOS's own; one of the app's
// is known by the classes UIKit draws it with, which only the tree holds.
func (a *Adapter) alertNow(ctx context.Context) (screen, *alert, error) {
	got, err := a.read(ctx)
	if err != nil {
		return got, nil, err
	}
	if got.alert != nil {
		return got, &alert{title: got.alert.Title, message: got.alert.Message, buttons: got.alert.Buttons}, nil
	}
	return got, appAlert(got.tree), nil
}

func alertClass(n *treeNode) bool { return strings.Contains(n.Class, "AlertController") }

// appAlert is the topmost alert the app's tree holds: what lies under the outermost view UIKit made for it. Its texts are in
// reading order, the title first; a button and the text on it are one.
func appAlert(tree []treeNode) *alert {
	byID := make(map[int64]*treeNode, len(tree))
	for i := range tree {
		byID[tree[i].ID] = &tree[i]
	}
	groups := map[int64]*alert{}
	var top *alert
	for i := range tree {
		n := &tree[i]
		root, button := (*treeNode)(nil), n.Button
		for at, steps := n, 0; at != nil && steps < len(tree); at, steps = byID[at.Parent], steps+1 {
			if alertClass(at) {
				root = at
			}
			button = button || strings.Contains(at.Class, "ActionView")
			if at.Parent == at.ID {
				break
			}
		}
		if root == nil || n.Visible != nil && !*n.Visible || n.Secure || n.IsSecure || n.Field {
			continue
		}
		group := groups[root.ID]
		if group == nil {
			group = &alert{}
			groups[root.ID] = group
		}
		text := n.Label
		if text == "" {
			text = n.Text
		}
		switch {
		case text == "":
		case button:
			if !slices.Contains(group.buttons, text) {
				group.buttons = append(group.buttons, text)
			}
		case group.title == "":
			group.title = text
		case group.message == "" && text != group.title:
			group.message = text
		}
		if len(group.buttons) > 0 {
			top = group
		}
	}
	return top
}

// The words of a button that says yes and of one that says no. Among several that say yes the earlier word wins: a grant
// that lasts is before one for this time only.
var (
	yesWords = []string{"allow while using app", "always allow", "allow full access", "allow", "ok", "yes", "continue", "confirm", "open",
		"save", "done", "turn on", "settings", "open settings", "allow once"}
	noWords = []string{"don't allow", "cancel", "no", "not now", "deny", "dismiss", "close", "later", "ask app not to track", "skip",
		"keep only selected photos"}
)

// choose is the button an accept or a dismiss presses; "" when the labels do not say. An only button ends the alert either way,
// and of two buttons one of which says no, the other one accepts.
func (al *alert) choose(accept bool) string {
	if len(al.buttons) == 1 {
		return al.buttons[0]
	}
	rank := func(words []string, button string) int {
		return slices.Index(words, strings.ReplaceAll(foldText(button), "\u2019", "'"))
	}
	words, others := yesWords, noWords
	if !accept {
		words, others = noWords, yesWords
	}
	best, bestRank := "", len(words)
	var unsaid []string
	for _, button := range al.buttons {
		if at := rank(words, button); at >= 0 && at < bestRank {
			best, bestRank = button, at
		} else if at < 0 && rank(others, button) < 0 {
			unsaid = append(unsaid, button)
		}
	}
	if best == "" && accept && len(unsaid) == 1 && len(al.buttons) == 2 {
		return unsaid[0]
	}
	return best
}

// alertGrace is how long accept and dismiss wait for an alert to show, and then for it to be gone.
const alertGrace = 2 * time.Second

// cmdAlert reads, awaits or answers the alert on the screen.
func cmdAlert(ctx context.Context, a *Adapter, s *session, p *commandParams) (any, error) {
	action, words := "get", p.Positionals
	if len(words) > 0 {
		action, words = strings.ToLower(words[0]), words[1:]
	}
	label := flagString(p, "label")
	acts := action == "accept" || action == "dismiss"
	if !acts && action != "get" && action != "wait" || len(words) > 1 {
		return nil, invalid("alert takes get, wait, accept or dismiss, and a time in ms", "invalid_args")
	}
	if label != "" && !acts {
		return nil, invalid("alert --label goes with accept and dismiss", "invalid_args")
	}
	_, limit, refused := waitLimit(p, append([]string{action}, words...))
	if refused != nil {
		return nil, refused
	}
	if len(words) == 1 && !numeric(words[0]) {
		return nil, errTime
	}
	switch {
	case action == "get":
		limit = 0
	case acts && len(words) == 0:
		limit = alertGrace
	}
	var got screen
	var up *alert
	waited, _, err := a.until(ctx, limit, func() (bool, error) {
		var err error
		got, up, err = a.alertNow(ctx)
		return up != nil, err
	})
	data := map[string]any{"platform": "ios", "action": action}
	switch {
	case err != nil:
		return nil, err
	case action == "get" && up == nil:
		data["kind"], data["status"], data["alert"], data["message"] = "alertStatus", "none", nil, "No alert visible"
		return data, nil
	case up == nil && action == "wait":
		return nil, waitedOut("alert-wait-timeout", "no alert showed", waited)
	case up == nil:
		return nil, &rpcError{Code: codeFailed, Reason: "alert-not-found", Message: "there is no alert to " + action,
			Hint: "agent-device snapshot shows the screen; press a button of the app's own by its ref"}
	}
	data["alert"], data["message"] = up.wire(), up.said()
	switch action {
	case "get":
		data["kind"], data["status"] = "alertStatus", "visible"
		return data, nil
	case "wait":
		data["kind"], data["waitedMs"] = "alertWait", waited
		return data, nil
	}
	return a.answerAlert(ctx, s, &got, up, label, data)
}

// answerAlert presses the button of an alert and reads the screen until that alert is gone.
func (a *Adapter) answerAlert(ctx context.Context, s *session, got *screen, up *alert, label string, data map[string]any) (any, error) {
	action, _ := data["action"].(string)
	button := up.choose(action == "accept")
	if label != "" {
		button = ""
		for _, b := range up.buttons {
			if foldText(b) == foldText(label) {
				button = b
			}
		}
	}
	shown := map[string]any{"alertTitle": up.title, "alertButtons": up.buttons}
	if button == "" {
		reason, why := "alert_button_undecided", "the alert's buttons do not say which one is "+action
		if label != "" {
			reason, why = "alert_button_not_found", "the alert has no button "+strconv.Quote(clip(label, 80))
		}
		return nil, &rpcError{Code: codeFailed, Reason: reason, Message: why, Details: shown,
			Hint: "name it: alert " + action + " --label, one of: " + strings.Join(up.buttons, ", ")}
	}
	var at *node
	for i := range got.nodes { // the last one is the topmost
		if n := &got.nodes[i]; n.Label == button && interactiveKinds[n.Kind] {
			at = n
		}
	}
	if at == nil {
		return nil, &rpcError{Code: codeFailed, Reason: "alert_button_not_found", Details: shown,
			Message: "the alert's button " + strconv.Quote(clip(button, 80)) + " is not on the screen"}
	}
	t := got.target(at)
	s.focus = focusUnknown
	if err := a.tap(ctx, &t); err != nil {
		return nil, err
	}
	_, gone, err := a.until(ctx, alertGrace, func() (bool, error) {
		_, now, err := a.alertNow(ctx)
		return now == nil || now.title != up.title || now.message != up.message || !slices.Equal(now.buttons, up.buttons), err
	})
	if err != nil {
		return nil, err
	}
	if !gone {
		return nil, &rpcError{Code: codeFailed, Reason: "alert-window-expired", Details: shown,
			Message: "pressed " + strconv.Quote(clip(button, 80)) + ", and the alert is still there"}
	}
	data["kind"], data["handled"], data["button"] = "alertHandled", true, button
	data["message"] = "Pressed " + strconv.Quote(button)
	return data, nil
}
