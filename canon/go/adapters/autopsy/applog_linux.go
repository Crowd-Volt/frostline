package autopsy

import (
	"fmt"

	domain "frostline/domain/autopsy"
	"frostline/ports"
)

// appLogName is the one file of an app run the engine is handed: the app's own stderr.
const appLogName = "stderr.log"

// appLogFolder shows a log the core pinned through the guest door as a folder of that one file, under app_run. The engine never
// opens anything by path here: the descriptor is the core's, the reads are its ranged reads, and the core closes it.
type appLogFolder struct {
	log ports.LogFile
	id  string
}

func appLog(log ports.LogFile) *appLogFolder {
	dev, ino := log.Identity()
	return &appLogFolder{log: log, id: fmt.Sprintf("app_run log %d:%d", dev, ino)}
}

func (f *appLogFolder) Label() string    { return "app_run" }
func (f *appLogFolder) Identity() string { return f.id }

func (f *appLogFolder) Dir(rel string) ([]domain.Entry, bool) {
	if rel != "" {
		return nil, false
	}
	return []domain.Entry{{Name: appLogName, Regular: true}}, true
}

func (f *appLogFolder) Open(rel string) (domain.File, domain.Refusal) {
	if rel != appLogName {
		return nil, domain.Refusal{}
	}
	return pinnedLog{f.log}, domain.Refusal{}
}

// pinnedLog is the pinned log as one analysis file: its Close leaves the descriptor to the core, which may hand it out again.
type pinnedLog struct{ ports.LogFile }

func (pinnedLog) Close() error     { return nil }
func (pinnedLog) ModTime() float64 { return 0 }
