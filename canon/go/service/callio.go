package service

import (
	"errors"
	"os"

	"frostline/api/wire"
)

var errFileSlot = errors.New("invalid input descriptor slot for this command")

// checkLegacyInput admits only an audited slot. The bridge quarantines the descriptor
// after authorization, before the Python process can read any bytes.
func checkLegacyInput(verb *Verb, specs []wire.FDSpec, files []*os.File) error {
	if verb.Name != "multitouch" || verb.Impl != ImplLegacy {
		if len(files) != 0 {
			return errFileSlot
		}
		return nil
	}
	if len(files) != 1 || len(specs) != 1 || specs[0].Name != "path" || specs[0].Kind != wire.FDInFile {
		return errFileSlot
	}
	return wire.CheckFD(specs[0].Kind, files[0])
}
