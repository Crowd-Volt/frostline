package agentdevice

import (
	"encoding/json"
	"strconv"
	"strings"
)

// specStringKeys and the two below are agent-device's device-spec keys. A request names one with a non-blank string, a
// non-empty deviceNeeds list or physical true. The adapter serves one existing device and picks none by spec, so a named
// key is refused the way the protocol says a daemon that cannot honour it must: UNSUPPORTED_OPERATION,
// device-spec-unsupported, details.keys.
var specStringKeys = []string{"osVersion", "imageTag", "deviceMode", "deviceBaseline"}

// specKeys lists the spec keys fields names, in a fixed order. A key holding a value of the wrong type counts as named.
func specKeys(fields map[string]json.RawMessage) []string {
	var named []string
	for _, key := range specStringKeys {
		if _, ok := namedField(fields, key); ok {
			named = append(named, key)
		}
	}
	if raw, ok := fields["deviceNeeds"]; ok && !isNull(raw) {
		var needs []string
		if json.Unmarshal(raw, &needs) != nil || len(needs) > 0 {
			named = append(named, "deviceNeeds")
		}
	}
	if raw, ok := fields["physical"]; ok && !isNull(raw) && string(raw) != "false" {
		named = append(named, "physical")
	}
	return named
}

// namedField reads a string field the request names: present, not null, and not blank. A non-string value is named too,
// with an empty text, so it can never equal the bound device.
func namedField(fields map[string]json.RawMessage, key string) (string, bool) {
	raw, ok := fields[key]
	if !ok || isNull(raw) {
		return "", false
	}
	var s string
	if json.Unmarshal(raw, &s) != nil {
		return "", true
	}
	s = strings.TrimSpace(s)
	return s, s != ""
}

func isNull(raw json.RawMessage) bool { return strings.TrimSpace(string(raw)) == "null" }

// targetRefusal refuses a command or lease whose fields aim it anywhere but this launch's device: a
// device, udid or serial naming another device, a platform other than iOS, a target other than mobile, a lease backend
// other than the iOS simulator, or a device-spec key. Without it such a request would run on the bound device while the client believes otherwise.
func (a *Adapter) targetRefusal(fields map[string]json.RawMessage, checkPlatform bool) *rpcError {
	for _, key := range []string{"device", "udid"} {
		if v, named := namedField(fields, key); named && v != a.device {
			return &rpcError{Code: codeUnsupported, Reason: "device_not_served",
				Message: "this frostline agent-device serves only device " + strconv.Quote(a.device) + "; " + key + " names another",
				Hint:    "start frostline agent-device --device NAME for another device"}
		}
	}
	if _, named := namedField(fields, "serial"); named {
		return platformRefusal("an Android serial")
	}
	if v, named := namedField(fields, "platform"); checkPlatform && named && v != "ios" && v != "apple" {
		return platformRefusal("platform " + strconv.Quote(clip(v, 24)))
	}
	for _, key := range []string{"leaseBackend", "backend"} {
		if v, named := namedField(fields, key); named && !iosBackends[v] {
			return platformRefusal("lease backend " + strconv.Quote(clip(v, 24)))
		}
	}
	if v, named := namedField(fields, "target"); named && v != "mobile" {
		return platformRefusal("target " + strconv.Quote(clip(v, 24)))
	}
	if keys := specKeys(fields); len(keys) > 0 {
		return &rpcError{Code: codeUnsupported, Reason: "device-spec-unsupported", Keys: keys,
			Message: "frostline agent-device serves one existing device and picks none by spec: " + strings.Join(keys, ", "),
			Hint:    "Drop --os, --image-tag, --device-mode, --device-baseline, --device-needs and --physical."}
	}
	return nil
}

// iosBackends are the lease backends that name an iOS device: a client asks ios-instance for --platform ios (0.21.48), and
// ios-simulator by name.
var iosBackends = map[string]bool{leaseBackend: true, "ios-instance": true}

func platformRefusal(what string) *rpcError {
	return &rpcError{Code: codeUnsupported, Reason: "platform_unsupported",
		Message: "frostline agent-device serves an iOS simulator only, not " + what}
}
