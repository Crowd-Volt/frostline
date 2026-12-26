package lifecycleverbs

import (
	"context"
	"slices"
	"strconv"
	"strings"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// `device accessibility [--text-size SIZE] [--contrast on|off] [--reduce-motion on|off]`: what Settings > Accessibility sets, on the
// up device. Each setting is one preference of the device and one Darwin notification: the running app reads the preference again
// when it hears the notification, and iOS then tells the app's own code. The verb writes with the device's own `defaults` and posts
// with its `notifyutil`, as `device keyboard` does (MEASURED on 4.38.48 with those two beside a running app: the app's content size
// category, isDarkerSystemColorsEnabled and isReduceMotionEnabled follow at once and their notifications fire). For contrast and
// motion it is the notification that empties libAccessibility's cache; its public one alone changes nothing.
//
// The settings are the phone's that is up: an app started later on it has them, the next phone does not. The device's preferences are
// saved with the app's data, so before its first change of a key the verb writes settingBefore + key beside it, with the value the
// device had, and the save (stack/tools/appdata.py undo_settings) puts that back. A setting this verb did not
// change, in Settings or with `test xctest --reduce-motion`, is kept.

// accessibilitySetting is one setting: its name in the reply, where the device keeps it, what tells the running app, and its values,
// each with what `defaults` prints for it. The first value is a new device's, which has no preference yet.
type accessibilitySetting struct {
	name, domain, key, changed string
	values                     [][2]string
	yesNo                      bool
}

const (
	accessibilityDomain = "com.apple.Accessibility"
	contentSize         = "UICTContentSizeCategory"
	settingBefore       = "FrostlineBefore."
)

func accessibilitySettings() []accessibilitySetting {
	return []accessibilitySetting{
		{name: "text_size", domain: "com.apple.UIKit", key: "UIPreferredContentSizeCategoryName",
			changed: "ApplePreferredContentSizeCategoryChangedNotification", values: [][2]string{
				{"large", contentSize + "L"}, {"extra-small", contentSize + "XS"}, {"small", contentSize + "S"}, {"medium", contentSize + "M"},
				{"extra-large", contentSize + "XL"}, {"extra-extra-large", contentSize + "XXL"}, {"extra-extra-extra-large", contentSize + "XXXL"},
				{"accessibility-medium", contentSize + "AccessibilityM"}, {"accessibility-large", contentSize + "AccessibilityL"},
				{"accessibility-extra-large", contentSize + "AccessibilityXL"}, {"accessibility-extra-extra-large", contentSize + "AccessibilityXXL"},
				{"accessibility-extra-extra-extra-large", contentSize + "AccessibilityXXXL"},
			}},
		{name: "contrast", domain: accessibilityDomain, key: "DarkenSystemColors",
			changed: "com.apple.accessibility.cache.darken.system.colors.enabled", values: [][2]string{{"off", "0"}, {"on", "1"}}, yesNo: true},
		{name: "reduce_motion", domain: accessibilityDomain, key: "ReduceMotionEnabled",
			changed: "com.apple.accessibility.cache.reduce.motion", values: [][2]string{{"off", "0"}, {"on", "1"}}, yesNo: true},
	}
}

// write is the `defaults write` that sets value, or nil when the setting has no such value.
func (s *accessibilitySetting) write(value string) []string {
	at := slices.IndexFunc(s.values, func(v [2]string) bool { return v[0] == value })
	if at == -1 {
		return nil
	}
	words := []string{"write", s.domain, s.key}
	if s.yesNo {
		return append(words, "-bool", map[string]string{"on": "YES", "off": "NO"}[value])
	}
	return append(words, s.values[at][1])
}

// printed finds key in what `defaults read DOMAIN` printed: a property list with one `KEY = VALUE;` a line.
func printed(domain, key string) (stored string, found bool) {
	for line := range strings.Lines(domain) {
		name, value, ok := strings.Cut(strings.TrimSpace(line), " = ")
		if ok && strings.Trim(name, `"`) == key {
			return strings.Trim(strings.TrimSuffix(value, ";"), `"`), true
		}
	}
	return "", false
}

// read is the setting's value in what `defaults read DOMAIN` printed. ok is false when the device keeps something there that is none
// of the values.
func (s *accessibilitySetting) read(domain string) (value string, ok bool) {
	stored, found := printed(domain, s.key)
	if !found {
		return s.values[0][0], true
	}
	for _, v := range s.values {
		if v[1] == stored {
			return v[0], true
		}
	}
	return "", false
}

// mark is the `defaults write` that keeps what the device had before the first change, or nil when an earlier call wrote it.
func (s *accessibilitySetting) mark(domain string) []string {
	if _, marked := printed(domain, settingBefore+s.key); marked {
		return nil
	}
	before, _ := printed(domain, s.key)
	return []string{"write", s.domain, settingBefore + s.key, "-string", before}
}

// Accessibility serves `device accessibility`. It stands on `device spawn`, as `device keyboard` does.
type Accessibility struct{ *Test }

// Native is the verb for the core's registry. Setting a value again leaves the device as it is.
func (h Accessibility) Native() service.Native {
	return service.Native{Name: "device accessibility", Handle: h.Handle, Repeat: service.Converges}
}

// Handle answers one call: it writes what was asked, reads what the device then has, tells the running app, and answers all three.
func (h Accessibility) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	refuse := func(f *service.Failure) (service.Reply, error) {
		return h.refuseLaunch(c, "device accessibility", started, f), nil
	}
	args, ok := typedArgs[schema.DeviceAccessibilityArgs](c.Args)
	if !ok {
		return refuse(failure(wire.CodeUsage, "device accessibility takes --text-size, --contrast and --reduce-motion"))
	}
	tree, err := h.Runner.Tree(ctx, launchTarget(c), &ports.TestIn{})
	if err != nil {
		return refuse(failureOf(err))
	}
	if tree.Prefix.IsZero() { // no device to run the tools on
		return refuse(cliFail("no-session", "no app is running: the settings are those of a phone that is up", nil))
	}
	settings := accessibilitySettings()
	asked := map[string]string{"text_size": deref(args.TextSize), "contrast": deref(args.Contrast), "reduce_motion": deref(args.ReduceMotion)}
	has, failed := h.apply(ctx, c, tree.Prefix, settings, asked)
	if failed != nil {
		return refuse(failed)
	}
	res := map[string]any{"ok": true}
	lines := make([]string, 0, len(settings))
	for i := range settings {
		name := settings[i].name
		res[name] = has[name]
		lines = append(lines, strings.ReplaceAll(name, "_", " ")+" "+has[name])
	}
	if asked["text_size"]+asked["contrast"]+asked["reduce_motion"] != "" {
		res["next"] = observe.SeeScreen().Hint("the running app was told; it is so until the phone goes down")
	}
	return h.reply(c, "device accessibility", started, res, func(m status.Marks) []string {
		return []string{m.OK + " " + strings.Join(lines, ", ")}
	})
}

// deviceRun runs one of the device's own tools and answers what it printed and its exit code.
type deviceRun func(tool string, words ...string) (string, int, *service.Failure)

// do runs a tool that answers with its exit code alone.
func (run deviceRun) do(tool string, words ...string) *service.Failure {
	if _, code, failed := run(tool, words...); failed != nil || code != 0 {
		return firstFailure(failed, toolExit(tool, code))
	}
	return nil
}

// domains is what `defaults` prints of the settings' preference domains, each read once.
func (run deviceRun) domains(settings []accessibilitySetting) (map[string]string, *service.Failure) {
	domains := map[string]string{}
	for i := range settings {
		domain := settings[i].domain
		if _, read := domains[domain]; read {
			continue
		}
		text, code, failed := run(deviceDefaults, "read", domain)
		if failed != nil || code > 1 || code == 1 && strings.TrimSpace(text) != "" { // 1 with nothing printed: the device has no such domain yet
			return nil, firstFailure(failed, toolExit(deviceDefaults, code))
		}
		domains[domain] = text
	}
	return domains, nil
}

// apply writes the settings asked for, each after the mark that lets the save undo it, reads all back, and only then tells the app of
// those written.
func (h Accessibility) apply(ctx context.Context, c *service.Request, tree model.GuestPath, settings []accessibilitySetting, asked map[string]string) (map[string]string, *service.Failure) {
	var run deviceRun = func(tool string, words ...string) (string, int, *service.Failure) {
		return h.deviceTool(ctx, c, tree, tool, words...)
	}
	var changes []accessibilitySetting
	for i := range settings {
		if s := &settings[i]; asked[s.name] != "" {
			if s.write(asked[s.name]) == nil {
				return nil, failure(wire.CodeUsage, "there is no "+strings.ReplaceAll(s.name, "_", " ")+" "+strconv.Quote(asked[s.name]))
			}
			changes = append(changes, *s)
		}
	}
	before, failed := run.domains(changes)
	if failed != nil {
		return nil, failed
	}
	for i := range changes {
		s := &changes[i]
		for _, words := range [][]string{s.mark(before[s.domain]), s.write(asked[s.name])} {
			if words == nil {
				continue // marked by an earlier call
			}
			if refused := run.do(deviceDefaults, words...); refused != nil {
				return nil, refused
			}
		}
	}
	now, failed := run.domains(settings)
	if failed != nil {
		return nil, failed
	}
	has := map[string]string{}
	for i := range settings {
		s := &settings[i]
		value, ok := s.read(now[s.domain])
		if !ok || asked[s.name] != "" && value != asked[s.name] {
			return nil, cliFail("no-effect", "the device's "+s.domain+" "+s.key+" did not take the value", nil)
		}
		has[s.name] = value
	}
	for i := range changes {
		if refused := run.do(deviceNotify, "-p", changes[i].changed); refused != nil {
			return nil, refused
		}
	}
	return has, nil
}

func toolExit(tool string, code int) *service.Failure {
	return cliFail("device-failed", "the device's "+tool+" exited "+strconv.Itoa(code), nil)
}

func firstFailure(first, other *service.Failure) *service.Failure {
	if first != nil {
		return first
	}
	return other
}
