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
	var expected wire.FDSpec
	if verb.Impl == ImplLegacy {
		switch verb.Name {
		case "multitouch":
			expected = wire.FDSpec{Name: "path", Kind: wire.FDInFile}
		case "add":
			expected = wire.FDSpec{Name: "source", Kind: wire.FDInDir}
		case "test":
			expected = wire.FDSpec{Name: "target", Kind: wire.FDInDir}
		case "flow":
			expected = wire.FDSpec{Name: "file", Kind: wire.FDInFile}
		case "push-file":
			expected = wire.FDSpec{Name: "source", Kind: wire.FDInFile}
		}
	}
	if expected.Name == "" {
		if len(files) != 0 {
			return errFileSlot
		}
		return nil
	}
	if len(files) != 1 || len(specs) != 1 || specs[0] != expected {
		return errFileSlot
	}
	return wire.CheckFD(expected.Kind, files[0])
}
