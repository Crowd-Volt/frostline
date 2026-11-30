package ports

import (
	"context"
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

// ReportHost is what `report` reads beyond the box's runs and logs (LogHost): facts the host keeps, and the doctor's findings.
type ReportHost interface {
	// Facts reads the kit and host facts. It never fails: what cannot be read is left out.
	Facts(ctx context.Context) ReportFacts
	// Doctor runs the compatibility doctor over a run folder and returns the doctor.json it wrote, nil when it wrote none.
	Doctor(ctx context.Context, run string) []byte
	// Stage puts data in a file nobody else can open or change and returns a read-only descriptor of it; the file's name is gone
	// already, so the holder can neither find it nor rewrite what was written.
	Stage(data []byte) (*os.File, error)
}
