// Package brokercmd is the type check of a Code Mode script before it runs (Check), in the process of the run's broker, and the
// front's private command the check's compiler starts in: its jail.
package brokercmd

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"time"

	"frostline/codemode"
	"frostline/codemode/typecheck"
)

// JailCommand is `_tsc-jail COMPILER_FOLDER CHECK_FOLDER EXECUTABLE ARG...`.
const JailCommand = "_tsc-jail"

// CompilerFolder is where a kit keeps the pinned compiler.
func CompilerFolder(kit string) string { return filepath.Join(kit, "stack", "tools", "frostline-tsc") }

// Run answers argv when it is the jail command, for the kit the front belongs to: its exit status and true.
func Run(argv []string, errs io.Writer, kit string) (int, bool) {
	if len(argv) < 2 || argv[0] != JailCommand {
		return 0, false
	}
	err := jailArguments(argv[1:], kit, os.Getenv("XDG_RUNTIME_DIR"))
	if err == nil {
		err = typecheck.Jail(argv[1:])
	}
	if err != nil {
		_, _ = fmt.Fprintln(errs, "frostline:", err) // the status says it failed; nothing is left to do if this cannot be written
		return 125, true
	}
	return 0, true
}

var errJailArguments = errors.New("the checker's jail runs only the kit's compiler, on descriptor 3, in a check folder")

// jailArguments admits only the jail the type check starts (typecheck.Pinned.Run): the kit's compiler folder, a check folder
// the check made in the account's runtime folder, and the verified compiler on descriptor 3. Anyone who may run the front could
// otherwise name any program and any folder to read (a forced-command key whose gate admits `frostline ARGS` included).
func jailArguments(args []string, kit, runtimeFolder string) error {
	if runtimeFolder == "" {
		runtimeFolder = os.TempDir() // where the check folder is made then (os.MkdirTemp)
	}
	if len(args) < 3 || args[0] != CompilerFolder(kit) || args[2] != "/proc/self/fd/3" ||
		filepath.Dir(args[1]) != filepath.Clean(runtimeFolder) || !strings.HasPrefix(filepath.Base(args[1]), typecheck.CheckFolderPrefix) {
		return errJailArguments
	}
	return nil
}

// checkInPlace checks the script while holding one of the account's checker places, and logs a check that could not be made.
func checkInPlace(ctx context.Context, request *typecheck.Request, surface *typecheck.Surface, compiler typecheck.Compiler,
	runtimeFolder string) typecheck.Report {
	if typecheck.Skips(request.Script) {
		return typecheck.Check(ctx, request, surface, compiler)
	}
	var report typecheck.Report
	began := time.Now()
	release, err := takePlace(ctx, runtimeFolder, placeWait)
	typecheck.StagesOf(ctx).Since("place", began)
	if err != nil {
		report = typecheck.Report{Verdict: typecheck.Unavailable, Reason: err.Error()}
	} else {
		defer release()
		report = typecheck.Check(ctx, request, surface, compiler)
	}
	if report.Verdict == typecheck.Unavailable {
		noteUnchecked(markFolder(runtimeFolder), report.Reason, toSystemLog)
	}
	return report
}

// Surface is what the check reads of kit's catalog. The check declarations depend only on the kit's capabilities (the contract
// is this binary's own), so the last ones are kept: a session's checks do not parse the catalog again (MEASURED 3 ms a check).
func Surface(kit string) (*typecheck.Surface, error) {
	capabilities := codemode.KitCapabilities(kit)
	lastSurface.mu.Lock()
	defer lastSurface.mu.Unlock()
	if lastSurface.surface != nil && slices.Equal(lastSurface.capabilities, capabilities) {
		return lastSurface.surface, nil
	}
	loaded, err := codemode.Load(capabilities)
	if err != nil {
		return nil, fmt.Errorf("load the catalog: %w", err)
	}
	surface, err := typecheck.SurfaceOf(loaded)
	if err != nil {
		return nil, fmt.Errorf("render the check declarations: %w", err)
	}
	lastSurface.capabilities, lastSurface.surface = slices.Clone(capabilities), surface
	return surface, nil
}

// lastSurface is the last check surface rendered, and the capabilities it was rendered for.
var lastSurface struct { //nolint:gochecknoglobals // one per process, as codemode.KitCapabilities keeps its last kit
	surface      *typecheck.Surface
	capabilities []codemode.Capability
	mu           sync.Mutex
}

// Check is the type check of one script as the broker reads it ({"refused": ...} or {"reply": ...}), in this process: only the
// compiler runs in its own jail.
func Check(ctx context.Context, request *typecheck.Request, kit string, compiler typecheck.Compiler) ([]byte, error) {
	stages, began := &typecheck.Stages{}, time.Now()
	ctx = typecheck.WithStages(ctx, stages)
	if typecheck.Skips(request.Script) { // a script that opted out needs no catalog
		report := typecheck.Report{Verdict: typecheck.Skipped}
		answer, err := report.Broker(request.Lang)
		if err != nil {
			return nil, fmt.Errorf("answer the type check: %w", err)
		}
		return answer, nil
	}
	surface, err := Surface(kit)
	if err != nil {
		return nil, err
	}
	stages.Since("catalog", began)
	report := checkInPlace(ctx, request, surface, compiler, os.Getenv("XDG_RUNTIME_DIR"))
	stages.Since("total", began)
	report.Stages = stages.MS()
	answer, err := report.Broker(request.Lang)
	if err != nil {
		return nil, fmt.Errorf("answer the type check: %w", err)
	}
	return answer, nil
}
