package pyruntime

import (
	"context"
	"strconv"

	"frostline/ports"
)

var _ ports.DeviceSettings = Runtime{}

// setting asks the runtime to change one setting of the device the caller means (`_runtime device`).
func (r Runtime) setting(ctx context.Context, as ports.RunAs, method string, spec any) (ports.Report, error) {
	obj, err := r.call(ctx, as, "device", method, spec)
	if err != nil {
		return nil, err
	}
	for _, key := range []string{"cmd", "ms"} { // the step's own name and clock are the verb's to give
		delete(obj, key)
	}
	return obj, nil
}

// Appearance implements ports.DeviceSettings.
func (r Runtime) Appearance(ctx context.Context, as ports.RunAs, style, wait string) (ports.Report, error) {
	spec := map[string]any{"style": style}
	if seconds, err := strconv.ParseFloat(wait, 64); err == nil { // a number of app seconds, as the CLI's own parser makes it
		spec["wait"] = seconds
	} else if wait != "" { // a duration (2s, wall:8s): the runtime reads it
		spec["wait"] = wait
	}
	return r.setting(ctx, as, "device.appearance", spec)
}

// Rotate implements ports.DeviceSettings.
func (r Runtime) Rotate(ctx context.Context, as ports.RunAs, orientation string) (ports.Report, error) {
	return r.setting(ctx, as, "device.rotate", map[string]string{"orientation": orientation})
}
