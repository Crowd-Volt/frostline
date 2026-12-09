package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"strings"

	"frostline/api/wire"
	"frostline/render"
	"frostline/schema"
	"frostline/service"
)

// Version serves `frostline version` (frostline_core.kit_version): the kit's release, its pins and the source offer of the
// Darling fork it carries, from the installed kit's own files. It is the answer the front gives a caller on the box itself.
type Version struct {
	Kit render.KitFiles
}

// Handle answers one version call: the JSON object, or its short terminal lines, or with --licence the source offer.
func (h *Version) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	view := render.VersionView{JSON: c.Output == wire.OutputJSON || c.Reply == wire.ReplyTyped}
	if args, ok := typedArgs[schema.VersionArgs](c.Args); ok && args.Licence != nil {
		view.Licence = *args.Licence
	}
	var body bytes.Buffer
	if err := render.Version(ctx, &body, h.Kit, view); err != nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the kit's version could not be read")
	}
	if c.Reply == wire.ReplyTyped {
		return service.Reply{Started: true, Result: json.RawMessage(strings.TrimSpace(body.String()))}, nil
	}
	if _, err := fmt.Fprint(c.Stdout, body.String()); err != nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "could not write version")
	}
	return service.Reply{Started: true}, nil
}

// Native is version, ready to register: it reads kit files and changes nothing.
func (h *Version) Native() service.Native {
	return service.Native{Name: "version", Handle: h.Handle, Repeat: service.ReadOnly}
}
