package lifecycleverbs

import (
	"bytes"
	"context"
	"slices"
	"strconv"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// `device keyboard add|remove|list [ID]`: a third-party keyboard (a keyboard extension the device has registered) enabled on the up
// device, as Settings > General > Keyboard > Keyboards enables one on a simulator. The device registers the extensions of the app it
// runs (MEASURED on 4.38.36: pluginkit on a TypeLab launch lists TypeLab's keyboard, not those of other added apps), so the
// device's own pluginkit says which ids add takes. UIKit takes the device's keyboards from two global
// preferences: AppleKeyboards (the list, the system keyboard first) and AppleKeyboardsExpanded (without it UIKit uses the
// locale's defaults and never reads the list). The verb writes both with the device's own `defaults` and posts the notification
// UIKit listens for, so the running app takes the list at once (MEASURED on 4.38.36: the next keyboard shown has the globe key and
// the added keyboard, and a remove takes it away the same way; no relaunch).

const (
	keyboardsChanged = "AppleKeyboardsPreferencesChangedNotification"
	deviceDefaults   = "/usr/bin/defaults"
	deviceNotify     = "/usr/bin/notifyutil"
	devicePluginkit  = "/usr/bin/pluginkit"
	keyboardPoint    = "com.apple.keyboard-service"
	// maxToolText bounds what a device tool printed: the device writes it, and a list or a value is a few lines.
	maxToolText = 64 << 10
	// deviceToolSeconds bounds one device tool run of a verb.
	deviceToolSeconds = 60
)

// Keyboard serves `device keyboard`. It stands on `device spawn`: each change is the device's own tools, run in its launch tree.
type Keyboard struct{ *Test }

// Native is the verb for the core's registry. Calls on one device run one at a time: each reads the list, then writes it.
func (h Keyboard) Native() service.Native {
	return service.Native{Name: "device keyboard", Handle: h.Handle, Repeat: service.Converges}
}

// Handle answers one call.
func (h Keyboard) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	args, ok := typedArgs[schema.DeviceKeyboardArgs](c.Args)
	if !ok {
		return service.Reply{}, failure(wire.CodeUsage, "device keyboard takes add, remove or list")
	}
	change, id := deref(args.Change), deref(args.Id)
	usage := func(message string) (service.Reply, error) {
		return h.refusedKeyboard(c, started, cliFail("usage", message, map[string]any{"next": nextstep.Frostline("device", "keyboard", "list")})), nil
	}
	switch {
	case change != "add" && change != "remove" && change != "list":
		return usage("device keyboard takes add, remove or list first: device keyboard add org.example.app.keyboard")
	case change == "list" && id != "":
		return usage("device keyboard list takes no id")
	case change != "list" && !keyboardID(id):
		return usage("device keyboard " + change + " takes the keyboard extension's bundle id (letters, digits, '.', '-' and '_')")
	}
	tree, err := h.Runner.Tree(ctx, launchTarget(c), &ports.TestIn{})
	if err != nil {
		return h.refusedKeyboard(c, started, failureOf(err)), nil
	}
	if tree.Prefix.IsZero() { // no device to run the tools on: the first one's exit status, as the device tool answers it
		return h.refusedKeyboard(c, started, cliFail("device-failed", "the device's pluginkit exited "+strconv.Itoa(tree.Exit), nil)), nil
	}
	text, code, failed := h.deviceTool(ctx, c, tree.Prefix, devicePluginkit, "-m", "-p", keyboardPoint)
	if failed == nil && code != 0 {
		failed = cliFail("device-failed", "the device's pluginkit exited "+strconv.Itoa(code), nil)
	}
	if failed != nil {
		return h.refusedKeyboard(c, started, failed), nil
	}
	available := parseRegistered(text)
	if change == "add" && !slices.Contains(available, id) {
		return usage(notAvailable(id, available))
	}
	text, code, failed = h.deviceTool(ctx, c, tree.Prefix, deviceDefaults, "read", "-g", "AppleKeyboards")
	if failed != nil {
		return h.refusedKeyboard(c, started, failed), nil
	}
	list, set := parseKeyboards(text)
	if code > 1 || !set && (code == 0 || strings.TrimSpace(text) != "") { // 1 with nothing printed: the list is not set
		return h.refusedKeyboard(c, started, cliFail("device-failed", "the device's keyboard list (AppleKeyboards) is not a list of names", nil)), nil
	}
	if change == "list" {
		return h.keyboardReply(c, started, change, "", withKeyboard(list, set, "", false), available)
	}
	if change == "remove" && !slices.Contains(list, id) {
		return usage(strconv.Quote(id) + " is not enabled on this device. Enabled: " + strings.Join(withKeyboard(list, set, "", false), ", "))
	}
	next := withKeyboard(list, set, id, change == "add")
	for _, argv := range [][]string{
		append([]string{deviceDefaults, "write", "-g", "AppleKeyboards", "-array"}, next...),
		{deviceDefaults, "write", "-g", "AppleKeyboardsExpanded", "-bool", "YES"},
		{deviceNotify, "-p", keyboardsChanged},
	} {
		if _, code, failed := h.deviceTool(ctx, c, tree.Prefix, argv[0], argv[1:]...); failed != nil || code != 0 {
			if failed == nil {
				failed = cliFail("device-failed", "the device's "+argv[0]+" "+argv[1]+" exited "+strconv.Itoa(code), nil)
			}
			return h.refusedKeyboard(c, started, failed), nil
		}
	}
	return h.keyboardReply(c, started, change, id, next, available)
}

// notAvailable is add's refusal of an id the device has not registered: it names the ones it has.
func notAvailable(id string, available []string) string {
	if len(available) == 0 {
		return strconv.Quote(id) + " is not a keyboard on this device: the apps this session ran have no keyboard extension. " +
			otherApp
	}
	return strconv.Quote(id) + " is not a keyboard on this device. Its keyboards (of the apps this session ran): " +
		strings.Join(available, ", ") + ". " + otherApp
}

// otherApp says why a keyboard of another app is not on the device: the device registers the keyboards of the app it runs, and
// relaunch --app takes only new builds of the session's own app.
const otherApp = "A keyboard of another app is not on this device: relaunch --app takes only new builds of this session's app"

// deviceTool runs one of the device's own tools (argv[0] and its words) in the launch tree of the up device whose prefix is tree,
// as `device spawn` does, and answers what it printed and its exit status.
func (h *Test) deviceTool(ctx context.Context, c *service.Request, tree model.GuestPath, tool string, words ...string) (string, int, *service.Failure) {
	st, err := h.newStage(ports.ScratchTest, tree)
	if err != nil {
		return "", 0, stageFailure(err, "could not stage the device tool")
	}
	defer st.remove()
	argv := append([]string{"--said-dir=" + st.root, "--timeout=" + strconv.Itoa(deviceToolSeconds), "--", tool}, words...)
	res, err := h.Runner.Spawn(ctx, launchTarget(c), &ports.TestIn{Argv: argv})
	if err != nil {
		return "", 0, failureOf(err)
	}
	var out bytes.Buffer
	if err := st.say(st.root, "headless.stdout", &out); err != nil {
		return "", 0, lostOutput(err)
	}
	if out.Len() > maxToolText {
		return "", 0, cliFail("device-failed", "the device's "+tool+" printed more than a list or a value", nil)
	}
	code, ok := plain(res)["exit"].(float64)
	if !ok {
		return "", 0, cliFail("internal", "the device tool answered no exit status", map[string]any{"next": reportIt()})
	}
	return out.String(), int(code), nil
}

// keyboardReply is the answer: the change, the device's enabled list and the keyboards it has registered (what add takes).
func (h Keyboard) keyboardReply(c *service.Request, started time.Time, change, id string, enabled, available []string) (service.Reply, error) {
	if available == nil {
		available = []string{}
	}
	res := map[string]any{"ok": true, "change": change, "enabled": enabled, "available": available}
	if id != "" {
		res["id"] = id
	}
	switch {
	case change == "add":
		res["next"] = nextstep.Frostline("look").Hint("tap a text field first: the keyboard's globe key (Next keyboard) switches to it, and then look has its keys")
	case change == "list" && len(available) == 0:
		res["next"] = nextstep.Words(otherApp)
	}
	return h.reply(c, "device keyboard", started, res, func(status.Marks) []string { return keyboardLines(change, id, enabled, available) })
}

// keyboardLines is the human answer.
func keyboardLines(change, id string, enabled, available []string) []string {
	var lines []string
	switch change {
	case "add":
		lines = append(lines, "Enabled "+id+". Tap a text field; the globe key switches to it.")
	case "remove":
		lines = append(lines, "Disabled "+id+".")
	}
	lines = append(lines, "Enabled on this device: "+strings.Join(enabled, ", "))
	if change == "list" {
		if len(available) == 0 {
			lines = append(lines, "The apps this session ran have no keyboard extension. "+otherApp+".")
		} else {
			lines = append(lines, "Keyboards to add: "+strings.Join(available, ", "))
		}
	}
	return lines
}

func (h Keyboard) refusedKeyboard(c *service.Request, started time.Time, f *service.Failure) service.Reply {
	return h.refuseLaunch(c, "device keyboard", started, f)
}
