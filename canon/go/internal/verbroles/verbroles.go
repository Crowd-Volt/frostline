// Package verbroles renders the Go table of what each verb's manifest declares about its place in the core's machinery and
// the shared-box rules (core_role, guard.device_gate, guard.shared_box), for schemagen.
package verbroles

import (
	"encoding/json"
	"fmt"
	"slices"
	"strings"
)

// Render is the table: every top-level verb, sorted, with its declared roles.
func Render(verbs map[string]json.RawMessage) (string, error) {
	var names []string
	for name := range verbs {
		if !strings.Contains(name, " ") {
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
			}
		}
		if err := json.Unmarshal(verbs[name], &entry); err != nil {
			return "", fmt.Errorf("roles %s: %w", name, err)
		}
		g := entry.Manifest.Guard
		if g.DeviceGate == "" || g.SharedBox == "" {
			return "", fmt.Errorf("roles %s: the manifest declares no guard.device_gate and guard.shared_box", name)
		}
		fmt.Fprintf(&result, "%q: {CoreRole: %q, DeviceGate: %q, SharedBox: %q},\n", name, entry.Manifest.CoreRole, g.DeviceGate, g.SharedBox)
	}
	result.WriteString("}\n")
	return result.String(), nil
}


// Routes is the Go table of the core admission decision of every verb and alias (root.json core_routes).
func Routes(raw json.RawMessage, verbs map[string]json.RawMessage) (string, error) {
	var statuses map[string]string
	if len(raw) != 0 {
		if err := json.Unmarshal(raw, &statuses); err != nil {
			return "", fmt.Errorf("core admission catalog: %w", err)
		}
	}
	routes := make(map[string]string)
	for name, data := range verbs {
		if strings.Contains(name, " ") {
			continue
		}
		var entry struct{ Aliases []string }
		if err := json.Unmarshal(data, &entry); err != nil {
			return "", fmt.Errorf("core route %s: %w", name, err)
		}
		decision := statuses[name]
		routes[name] = decision
		for _, alias := range entry.Aliases {
			routes[alias] = decision
		}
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
