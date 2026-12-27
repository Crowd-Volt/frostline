package service

import (
	"errors"
	"os"
	"path/filepath"
	"strconv"
	"strings"

	"frostline/api/wire"
)

// errFileSlot is a file or folder that the command does not take. The client refuses what a person can type in its own words first.
var errFileSlot = errors.New("this command does not take the file or folder that was sent with it")

// errTwoApps is a launch that names its app twice.
var errTwoApps = errors.New("name the app once: pass NAME or --app PATH, not both; nothing ran")

// checkLegacyInput admits only an audited slot. The bridge quarantines the descriptor
// after authorization, before the Python process can read any bytes.
func checkLegacyInput(verb *Verb, specs []wire.FDSpec, files []*os.File) error {
	var expected wire.FDSpec
	if verb.Name == "app add" { // Go's: the caller's app folder as a tar, or one archive file (.zip, .tar, .tar.gz, .tgz)
		if len(files) != 1 || len(specs) != 1 || specs[0].Name != "source" || (specs[0].Kind != wire.FDInDir && specs[0].Kind != wire.FDInFile) {
			return errFileSlot
		}
		return wire.CheckFD(specs[0].Kind, files[0])
	}
	if verb.Name == "test flow" { // Go's: the flow's folder as a tar, and an app folder when --app names a path (the verb refuses it in words)
		if len(files) < 1 || len(files) > 2 || len(specs) != len(files) || specs[0] != (wire.FDSpec{Name: "file", Kind: wire.FDInDir}) ||
			len(specs) == 2 && specs[1] != (wire.FDSpec{Name: "app", Kind: wire.FDInDir}) {
			return errFileSlot
		}
		for _, file := range files {
			if err := wire.CheckFD(wire.FDInDir, file); err != nil {
				return err
			}
		}
		return nil
	}
	if verb.Name == "up" || verb.Name == "relaunch" { // Go's: the caller's app folder as a tar (the verb installs it), or no folder
		if len(specs) == 0 && len(files) == 0 {
			return nil
		}
		if len(specs) != 1 || len(files) != 1 || specs[0].Kind != wire.FDInDir {
			return errFileSlot
		}
		return wire.CheckFD(wire.FDInDir, files[0])
	}
	if verb.Name == "test" { // Go's (xctest): the products as one tar (a static list too), then a tar for each --same-path folder, in order
		if len(files) < 1 || len(specs) != len(files) || specs[0] != (wire.FDSpec{Name: "target", Kind: wire.FDInDir}) {
			return errFileSlot
		}
		for i, spec := range specs[1:] {
			if spec.Kind != wire.FDInDir || spec.Name != wire.SlotName("same_path-"+strconv.Itoa(i)) {
				return errFileSlot
			}
		}
		for i, spec := range specs {
			if err := wire.CheckFD(spec.Kind, files[i]); err != nil {
				return err //nolint:wrapcheck // the descriptor's own refusal
			}
		}
		return nil
	}
	if verb.Name == "device spawn" { // Go's: a tar for each --same-path folder, in order; none when no folder is shown
		if len(specs) != len(files) {
			return errFileSlot
		}
		for i, spec := range specs {
			if spec.Kind != wire.FDInDir || spec.Name != wire.SlotName("same_path-"+strconv.Itoa(i)) {
				return errFileSlot
			}
			if err := wire.CheckFD(spec.Kind, files[i]); err != nil {
				return err //nolint:wrapcheck // the descriptor's own refusal
			}
		}
		return nil
	}
	if verb.Name == "device media" { // Go's: one file for each FILE, in order (takesInputList hands it every one)
		if len(specs) != len(files) {
			return errFileSlot
		}
		for i, spec := range specs {
			if spec.Kind != wire.FDInFile || spec.Name != wire.SlotName("files-"+strconv.Itoa(i)) {
				return errFileSlot
			}
			if err := wire.CheckFD(spec.Kind, files[i]); err != nil {
				return err //nolint:wrapcheck // the descriptor's own refusal
			}
		}
		return nil
	}
	if verb.Name == "state push" { // Go's: the file, or the tar of the folder or of stdin, and the app's Info.plist when the app is given by path
		return checkPushSlots(specs, files)
	}
	if verb.Name == "gesture" { // Go's: the paths file of `gesture multitouch` (the list's first value); pinch and drag take no file
		if len(files) == 0 && len(specs) == 0 {
			return nil
		}
		expected = wire.FDSpec{Name: "values-0", Kind: wire.FDInFile}
	}
	if verb.Name == "device camera" { // Go's: the --image picture the front opened; none without --image
		if len(files) == 0 && len(specs) == 0 {
			return nil
		}
		expected = wire.FDSpec{Name: "image", Kind: wire.FDInFile}
	}
	if verb.Name == "net" { // Go's: the --file body of `net fake` the front opened; the other forms take no file
		if len(files) == 0 && len(specs) == 0 {
			return nil
		}
		expected = wire.FDSpec{Name: "file", Kind: wire.FDInFile}
	}
	if verb.Name == "device push" { // Go's: the payload file the front opened; stdin (-) and --payload-text send none
		if len(files) == 0 && len(specs) == 0 {
			return nil
		}
		expected = wire.FDSpec{Name: "payload", Kind: wire.FDInFile}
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
	if len(specs) == 2 && !filepath.IsAbs(FileArgument(args, "app")) { // the Info.plist of an app is for an app given by its path
		return errFileSlot
	}
	return nil
}

// checkLaunchAppBinding pairs one quarantined app bundle with the selected field.
func checkLaunchAppBinding(args Args, specs []wire.FDSpec) error {
	app, target := FileArgument(args, "app"), FileArgument(args, "target")
	if app != "" && target != "" {
		return errTwoApps
	}
	path, slot := app, wire.SlotName("app")
	if target != "" {
		path, slot = target, "target"
	}
	if len(specs) == 0 {
		// A path with no folder behind it is an installed app named by its path (a member cannot open STATE/apps, so the client
		// sends it as written) or one that is not there: the launch step looks it up in the registry only, never on the
		// service's disk, and answers the owner's refusal or not-found. The client makes every other spelling absolute.
		if strings.HasPrefix(path, "./") || strings.HasPrefix(path, "../") || strings.HasPrefix(path, "~/") {
			return errFileSlot
		}
		if filepath.IsAbs(path) && (filepath.Clean(path) != path || strings.ContainsRune(path, 0) || filepath.Ext(path) != ".app" || filepath.Base(path) == ".app") {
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

// takesInputList says the verb's handler reads every file of the call: the first as InputFile, the rest as Inputs, in slot order.
// A verb whose slots above take a list of files is here, or its handler sees only the first.
func takesInputList(verb string, flowCall bool) bool {
	switch verb {
	case "test":
		return !flowCall
	case "device spawn", "device media":
		return true
	}
	return false
}
