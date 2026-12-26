package lifecycleverbs

import (
	"context"
	"path/filepath"
	"strings"

	"frostline/ports"
)

// ownBuild is the build a device was started with, or was last given by `relaunch --app`, as its session's record names it: the
// registry app it was filed as, and the copy its launch made. Under the name another build may lie by now (every Flutter app is
// a Runner.app). The copy is never written, and stays while a live session runs it.
type ownBuild struct {
	// Path is the registry app: the launch options saved for the name still count.
	Path string `json:"source"`
	// Copy is the copy's folder, Receipt the sha256 of its receipt, which names every file and its bytes.
	Copy    string `json:"dir"`
	Receipt string `json:"receipt_sha256"`
	Bundle  string `json:"bundle_id"`
	// Signature is what its files are, wherever they lie (frostline_appstage.content_signature).
	Signature string `json:"signature,omitempty"`
	// Filed is the build filed at Path now (ports.AppAdded.Build), when that is the one to start and not the copy.
	Filed string `json:"-"`
}

// filedIn says whether a launch can be given that build. It cannot for an app outside the registry (iOS's own Settings, a test run's
// products) and for a record that names no copy: such an app is started by its name.
func (b *ownBuild) filedIn(appsDir string) bool {
	_, filed := relOf(appsDir, b.Path)
	return appsDir != "" && filed && b.Copy != "" && b.Receipt != ""
}

type ownBuildKey struct{}

// startingOwn gives the `up` that ctx is for the build to start, beside the name its words carry.
func startingOwn(ctx context.Context, own *ownBuild) context.Context {
	return context.WithValue(ctx, ownBuildKey{}, *own)
}

// ownInto asks the runtime for that build, when ctx names one, and answers its bundle id ("" for a launch by name).
func ownInto(ctx context.Context, spec *ports.BootSpec) (bundle string) {
	own, ok := ctx.Value(ownBuildKey{}).(ownBuild)
	if !ok {
		return ""
	}
	if spec.AppPath = own.Path; own.Filed != "" {
		spec.AppBuild = own.Filed
	} else {
		spec.AppCopy, spec.AppReceipt = own.Copy, own.Receipt
	}
	return own.Bundle
}

// appName is the name an app folder is filed under.
func appName(folder string) string { return strings.TrimSuffix(filepath.Base(folder), ".app") }

// recordedBuild is what a session's record, read whole, says of its app.
func recordedBuild(doc map[string]any) ownBuild {
	app, _ := doc["app"].(map[string]any)
	return ownBuild{Path: str(app, "source"), Copy: str(app, "dir"), Receipt: str(app, "receipt_sha256"), Bundle: str(app, "bundle_id"),
		Signature: str(app, "signature")}
}
