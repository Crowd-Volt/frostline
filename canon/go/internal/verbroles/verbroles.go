// Package verbroles renders the Go table of what each verb's manifest declares about its place in the core's machinery and
// the shared-box rules (core_role, guard.device_gate, guard.shared_box), for schemagen.
package verbroles

import (
	"encoding/json"
	"fmt"
	"slices"
	"strings"
)

// Render is the table: every top-level verb, sorted, with its declared roles and the authz sets it belongs to.
func Render(verbs map[string]json.RawMessage) (string, error) {
	var names []string
	for name := range verbs {
		if !strings.Contains(name, " ") || pathVerb(verbs[name]) {
			names = append(names, name)
		}
	}
	slices.Sort(names)
	var result strings.Builder
	result.WriteString("\nvar verbRoles = map[string]VerbRole{\n")
	for _, name := range names {
		var entry struct {
			Manifest struct {
				CoreRole string `json:"core_role"`
				Guard    struct {
					DeviceGate string `json:"device_gate"`
					SharedBox  string `json:"shared_box"`
				}
				Authz struct {
					Reads           []string `json:"reads"`
					Diagnostic      bool     `json:"diagnostic"`
					CarriesPrevious bool     `json:"carries_previous"`
					StopsSettle     bool     `json:"stops_settle"`
				}
			}
		}
		if err := json.Unmarshal(verbs[name], &entry); err != nil {
			return "", fmt.Errorf("roles %s: %w", name, err)
		}
		g, a := entry.Manifest.Guard, entry.Manifest.Authz
		if g.DeviceGate == "" || g.SharedBox == "" {
			return "", fmt.Errorf("roles %s: the manifest declares no guard.device_gate and guard.shared_box", name)
		}
		for _, set := range a.Reads {
			if !slices.Contains([]string{"open", "device", "resolved"}, set) {
				return "", fmt.Errorf("roles %s: authz.reads names %q, not open, device or resolved", name, set)
			}
		}
		fmt.Fprintf(&result, "%q: {CoreRole: %q, DeviceGate: %q, SharedBox: %q, ReadsOpen: %t, ReadsDevice: %t, ReadsResolved: %t, Diagnostic: %t, CarriesPrevious: %t, StopsSettle: %t},\n",
			name, entry.Manifest.CoreRole, g.DeviceGate, g.SharedBox, slices.Contains(a.Reads, "open"), slices.Contains(a.Reads, "device"),
			slices.Contains(a.Reads, "resolved"), a.Diagnostic, a.CarriesPrevious, a.StopsSettle)
	}
	result.WriteString("}\n")
	return result.String(), nil
}

// Routes is the Go table of the core admission decision of every verb (root.json core_routes).
func Routes(raw json.RawMessage, verbs map[string]json.RawMessage) (string, error) {
	var statuses map[string]string
	if len(raw) != 0 {
		if err := json.Unmarshal(raw, &statuses); err != nil {
			return "", fmt.Errorf("core admission catalog: %w", err)
		}
	}
	routes := make(map[string]string)
	for name := range verbs {
		if strings.Contains(name, " ") && !pathVerb(verbs[name]) {
			continue
		}
		routes[name] = statuses[name]
	}
	var names []string
	for name := range routes {
		names = append(names, name)
	}
	slices.Sort(names)
	var result strings.Builder
	result.WriteString("\nvar coreRoutes = map[string]RouteStatus{\n")
	for _, name := range names {
		fmt.Fprintf(&result, "%q: %q,\n", name, routes[name])
	}
	result.WriteString("}\n")
	return result.String(), nil
}

// pathVerb reports a row whose manifest says path_verb: a verb of its own on the wire (`state clear`), not a form of one.
func pathVerb(data json.RawMessage) bool {
	var entry struct {
		Manifest struct {
			PathVerb bool `json:"path_verb"`
		}
	}
	return json.Unmarshal(data, &entry) == nil && entry.Manifest.PathVerb
}
