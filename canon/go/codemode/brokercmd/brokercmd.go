// Package brokercmd answers the front's private commands, which the Code Mode script broker runs on its own box: search()
// in a script, the type check of a script before it runs, and the jail that check's compiler starts in.
package brokercmd

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"

	"frostline/codemode"
	"frostline/codemode/typecheck"
)

const (
	// TypecheckCommand is `_typecheck`: a typecheck.Request on stdin, the broker's answer on stdout.
	TypecheckCommand = "_typecheck"
	// JailCommand is `_tsc-jail COMPILER_FOLDER CHECK_FOLDER EXECUTABLE ARG...`.
	JailCommand = "_tsc-jail"
)

// maxRequest holds a script of the largest size and a long device list.
const maxRequest = 1 << 20

// CompilerFolder is where a kit keeps the pinned compiler.
func CompilerFolder(kit string) string { return filepath.Join(kit, "stack", "tools", "frostline-tsc") }

// Run answers argv when it is one of the private commands, for the kit the front belongs to: its exit status and true.
func Run(ctx context.Context, argv []string, in io.Reader, out, errs io.Writer, kit string) (int, bool) {
	var err error
	switch {
	case (len(argv) == 2 || len(argv) == 3) && argv[0] == codemode.SearchCommand:
		err = answerSearch(out, kit, argv[1], argv[2:])
	case len(argv) == 1 && argv[0] == TypecheckCommand:
		var self string
		if self, err = os.Executable(); err == nil {
			err = answerTypecheck(ctx, in, out, kit, typecheck.Pinned{Folder: CompilerFolder(kit), Self: self, Jail: JailCommand})
		}
	case len(argv) > 1 && argv[0] == JailCommand:
		if err = jailArguments(argv[1:], kit, os.Getenv("XDG_RUNTIME_DIR")); err == nil {
			err = typecheck.Jail(argv[1:])
		}
	default:
		return 0, false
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

// answerSearch answers search() with the device names the broker holds the run to: the words after ARGS are none, or one
// JSON list. The front never lists devices itself here: it does not know the run's authority.
func answerSearch(out io.Writer, kit, args string, named []string) error {
	var devices *[]string
	if len(named) == 1 {
		if err := json.Unmarshal([]byte(named[0]), &devices); err != nil {
			return fmt.Errorf("read the search's device names: %w", err)
		}
	}
	if err := codemode.AnswerSearch(out, kit, args, func() *[]string { return devices }); err != nil {
		return fmt.Errorf("answer the search: %w", err)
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
	if release, err := takePlace(ctx, runtimeFolder, placeWait); err != nil {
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

var errRequest = errors.New("the type check request is not one")

func answerTypecheck(ctx context.Context, in io.Reader, out io.Writer, kit string, compiler typecheck.Compiler) error {
	raw, err := io.ReadAll(io.LimitReader(in, maxRequest+1))
	if err != nil {
		return fmt.Errorf("read the type check request: %w", err)
	}
	var request typecheck.Request
	if len(raw) > maxRequest || json.Unmarshal(raw, &request) != nil {
		return errRequest
	}
	loaded, err := codemode.Load(codemode.KitCapabilities(kit))
	if err != nil {
		return fmt.Errorf("load the catalog: %w", err)
	}
	surface, err := typecheck.SurfaceOf(loaded)
	if err != nil {
		return fmt.Errorf("render the check declarations: %w", err)
	}
	report := checkInPlace(ctx, &request, surface, compiler, os.Getenv("XDG_RUNTIME_DIR"))
	answer, err := report.Broker(request.Lang)
	if err != nil {
		return fmt.Errorf("answer the type check: %w", err)
	}
	if _, err = out.Write(append(answer, '\n')); err != nil {
		return fmt.Errorf("print the type check's answer: %w", err)
	}
	return nil
}
