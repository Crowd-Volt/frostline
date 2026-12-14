package ports

import (
	"context"
	"frostline/domain/lifecycle"
	"os"
)

// ReportFacts are what a bundle says of the kit and the host, each as the JSON object the host read (nil when it could not).
type ReportFacts struct {
	// RecipeSHA is the digest of the kit's recipe, for the answer.
	RecipeSHA string
	// Kit is the installed kit: its home, state folder and the digests of its recipe, core and manifest.
	Kit []byte
	// Host is the machine: its system, kernel, processors and free disk.
	Host []byte
	// Setup is `frostline setup --status --json`, or the reason it could not be had.
	Setup []byte
}

// ReportHost is what `report` reads beyond the box's runs and logs (LogHost): facts the host keeps. The crash section of a bundle is the autopsy engine's (AutopsyEngine), not a report tool's.
type ReportHost interface {
	// Facts reads the kit and host facts. It never fails: what cannot be read is left out.
	Facts(ctx context.Context) ReportFacts
	// Stage puts data in a file nobody else can open or change and returns a read-only descriptor of it; the file's name is gone
	// already, so the holder can neither find it nor rewrite what was written.
	Stage(data []byte) (*os.File, error)
	// DeviceTypes lists the kit's device profiles (stack/devices), valid ones only: `device posture` reads the launch's own.
	DeviceTypes() ([]lifecycle.DeviceType, error)
}
