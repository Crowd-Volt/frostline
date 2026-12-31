//go:build linux

package run

import "frostline/codemode/runjson"

// noKeptScene says to a call that starts an app: a test begins, give the app nothing back of its scene (appdata.py, begins_a_test).
const noKeptScene = "FROSTLINE_KEPT_SCENE=0"

// begins is what a saved check says with a call that starts an app: the first start that it makes itself on a device gets nothing
// back of the app's scene from before the check. Its later starts do, as on a simulator, and so does every start of a free script.
func (b *Broker) begins(verb, device string) []string {
	if b.opts.Check == "" || verb != "up" && verb != "relaunch" {
		return nil
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.begun[device] {
		return nil
	}
	return []string{noKeptScene}
}

// began notes a start that begins answered for: one that worked, and not an up that found the app running.
func (b *Broker) began(said []string, device string, answer any) {
	reply, _ := answer.(map[string]any)
	if len(said) == 0 || !runjson.Truthy(reply["ok"]) || runjson.Truthy(reply["already"]) {
		return
	}
	b.begin(device)
}

// begin notes that the check, or its child in fl.each, has started the app on device.
func (b *Broker) begin(device string) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.begun == nil {
		b.begun = map[string]bool{}
	}
	b.begun[device] = true
}

// begunOn are those of devices on which the check has started the app: a child of fl.each goes on there, and begins on the others.
func (b *Broker) begunOn(devices []string) []any {
	b.mu.Lock()
	defer b.mu.Unlock()
	on := []any{}
	for _, device := range devices {
		if b.begun[device] {
			on = append(on, device)
		}
	}
	return on
}
