package service

import (
	"errors"
	"os"
	"path/filepath"
	"strings"

	"frostline/api/wire"
	"frostline/schema"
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
		case "up", "relaunch":
			if len(specs) == 0 && len(files) == 0 {
				return nil
			}
			if len(specs) != 1 || len(files) != 1 || specs[0].Kind != wire.FDInDir {
				return errFileSlot
			}
			return wire.CheckFD(wire.FDInDir, files[0])
		case "add":
			expected = wire.FDSpec{Name: "source", Kind: wire.FDInDir}
		case "test":
			expected = wire.FDSpec{Name: "target", Kind: wire.FDInDir}
		case "flow":
			expected = wire.FDSpec{Name: "file", Kind: wire.FDInFile}
		case "push-file":
			return checkPushSlots(specs, files)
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

func checkPushSlots(specs []wire.FDSpec, files []*os.File) error {
	if len(files) != len(specs) || len(specs) < 1 || len(specs) > 2 ||
		specs[0].Name != "source" || (specs[0].Kind != wire.FDInFile && specs[0].Kind != wire.FDInDir) {
		return errFileSlot
	}
	if err := wire.CheckFD(specs[0].Kind, files[0]); err != nil {
		return err
	}
	if len(specs) == 2 {
		if specs[1] != (wire.FDSpec{Name: "app", Kind: wire.FDInFile}) {
			return errFileSlot
		}
		return wire.CheckFD(wire.FDInFile, files[1])
	}
	return nil
}

func checkPushBindings(args Args, specs []wire.FDSpec) error {
	if FileArgument(args, "source") == "-" && specs[0].Kind != wire.FDInDir {
		return errFileSlot
	}
	if filepath.IsAbs(FileArgument(args, "app")) != (len(specs) == 2) {
		return errFileSlot
	}
	return nil
}

var errMemberAddNamespace = errors.New("member app uploads must use the caller's own registry namespace")

func checkMemberAddNamespace(args Args, account string) error {
	decoded, ok := args.(schemaArgs)
	if !ok {
		return errMemberAddNamespace
	}
	add, ok := decoded.typed.(*schema.AddArgs)
	if !ok || add == nil || account == "" || strings.ContainsRune(account, '.') || (add.Shared != nil && *add.Shared) {
		return errMemberAddNamespace
	}
	if add.Name != nil {
		if owner, _, qualified := strings.Cut(*add.Name, "/"); qualified && owner != account {
			return errMemberAddNamespace
		}
	}
	return nil
}

// checkLaunchAppBinding pairs one quarantined app bundle with the selected field.
func checkLaunchAppBinding(args Args, specs []wire.FDSpec) error {
	app, target := FileArgument(args, "app"), FileArgument(args, "target")
	if app != "" && target != "" {
		return errFileSlot
	}
	path, slot := app, wire.SlotName("app")
	if target != "" {
		path, slot = target, "target"
	}
	if len(specs) == 0 {
		if filepath.IsAbs(path) || strings.HasPrefix(path, "./") || strings.HasPrefix(path, "../") || strings.HasPrefix(path, "~/") {
			return errFileSlot
		}
		return nil
	}
	if specs[0].Name != slot || !filepath.IsAbs(path) || filepath.Clean(path) != path ||
		strings.ContainsRune(path, 0) || filepath.Ext(path) != ".app" || filepath.Base(path) == ".app" {
		return errFileSlot
	}
	return nil
}
