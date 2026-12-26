// Package typecheck checks a Code Mode script with TypeScript's native compiler before its first call.
//
// The compiler reads fl.check.d.ts (one signature per method), the DeviceName union of the run and the script. A wrong
// method, option, argument or device name is refused before anything runs; what a script does with replies and plain
// values comes back as warnings. The check is for correctness, not security: the core still decides every call, and a
// compiler that is missing, times out or crashes never blocks a run.
package typecheck

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"time"

	"frostline/codemode"
)

// Wall is how long the compiler may run.
const Wall = 2 * time.Second

const (
	maxRefusals = 20
	maxWarnings = 10
	fixHint     = "fix these lines; // @ts-nocheck as the first line skips the check"
)

var skip = regexp.MustCompile("^\ufeff?[ \t]*//[ \t]*@ts-nocheck\\b")

var options = []string{"--noEmit", "--ignoreConfig", "--strict", "false", "--target", "es2023", "--lib", "es2023", "--types", "",
	"--noResolve", "--skipLibCheck", "--pretty", "false"}

// Request is one script to check.
type Request struct {
	// Devices are the names the run's authority holds it to: the live devices the core lists for this session, or a
	// delegated token's pin; nil when there are none to hold names to, and then any name passes.
	Devices *[]string `json:"devices"`
	Script  string    `json:"script"`
	Lang    string    `json:"lang"`
	Device  string    `json:"device"` // the run's own device
}

// Verdict says how a check ended.
type Verdict string

const (
	// Passed lets the script run.
	Passed Verdict = "ok"
	// Refused stops it before its first call.
	Refused Verdict = "refused"
	// Skipped is a script that opted out.
	Skipped Verdict = "skipped"
	// Unavailable is a check that could not be made; the script runs.
	Unavailable Verdict = "unavailable"
)

// Report is the outcome of one check.
type Report struct {
	// Stages is how long each part of the check took, in ms (Stages.MS); nil unless the caller timed it.
	Stages      map[string]float64
	Verdict     Verdict
	Reason      string // why the check was unavailable
	Lang        string // "ts" for a script that was given as JavaScript and holds what only TypeScript has: it runs as TypeScript
	Diagnostics []Diagnostic
	Warnings    []Diagnostic
}

// Surface is what the check needs of the kit's catalog.
type Surface struct {
	// Meant is the call a wrong name most likely meant in a namespace ("" is d, "fl" the helpers) and that method's typed
	// signature, each "" when there is none.
	Meant        func(namespace, name string) (call, accepted string)
	Declarations string   // fl.check.d.ts
	Methods      []string // tap, motion.stop, ...
	Helpers      []string // the fl members
	LiteralTypes []string // the named unions of literals
}

// Compiler runs the TypeScript compiler on files in folder, which holds nothing else.
type Compiler interface {
	Run(ctx context.Context, folder string, args []string) (output []byte, status int, err error)
}

// Skips says whether the script opted out of the check.
func Skips(script string) bool { return skip.MatchString(script) }

// Check type-checks the request's script.
func Check(ctx context.Context, request *Request, surface *Surface, compiler Compiler) Report {
	if Skips(request.Script) {
		return Report{Verdict: Skipped}
	}
	report, err := check(ctx, request, surface, compiler)
	if err != nil {
		return Report{Verdict: Unavailable, Reason: clip(err.Error(), 200), Lang: report.Lang}
	}
	return report
}

// CheckFolderPrefix names the folder a check makes in the account's runtime folder; the jail admits no other (brokercmd).
const CheckFolderPrefix = "frostline-tc-"

var errStatus = errors.New("the checker's exit status does not match its output")

// scriptFiles are the files a check gives the compiler, in this order. A cold check writes only the script of its language; a
// warm checker holds both, the other one empty, so a script in one language never sees one in the other.
var scriptFiles = []string{"fl.check.d.ts", "session.d.ts", "script.js", "script.ts"} //nolint:gochecknoglobals // a constant list

// warmCompiler is a compiler that keeps running between checks (Warm): it is given the files' contents, not a folder.
type warmCompiler interface {
	diagnose(ctx context.Context, files map[string]string) ([]finding, error)
}

func check(ctx context.Context, request *Request, surface *Surface, compiler Compiler) (report Report, err error) {
	var devices []string
	known := request.Devices != nil
	if known {
		// the names d.on accepts: the run's device, the caller's devices, then those the script creates
		devices = codemode.DeviceNames([]string{request.Device}, *request.Devices, createdNames(tokenize(request.Script)))
	}
	name, javascript := "script.js", []string{"--allowJs", "--checkJs"}
	if request.Lang == "ts" {
		name, javascript = "script.ts", []string{}
	}
	files := map[string]string{"fl.check.d.ts": surface.Declarations, "session.d.ts": sessionDeclarations(devices, known),
		name: "async function __flScript() {\n" + request.Script + "\n}\n"}
	if warm, ok := compiler.(warmCompiler); ok {
		bounded, cancel := context.WithTimeout(ctx, Wall)
		found, warmErr := warm.diagnose(bounded, files)
		cancel()
		if warmErr == nil {
			if typesInJavaScript(request, found) {
				return checkTyped(ctx, request, surface, compiler)
			}
			return verdict(ctx, request, devices, known, surface, found), nil
		}
		// a check the warm checker could not make is made cold
	}
	output, status, err := runCold(ctx, compiler, files, append(slices.Clone(options), javascript...))
	if err != nil {
		return report, err
	}
	found, err := parse(string(output))
	if err != nil {
		return report, err
	}
	// 0 is a clean check, 1 and 2 are diagnostics; anything else, or the two disagreeing, is not a verdict
	if status < 0 || status > 2 || (status == 0) != (len(strings.TrimSpace(string(output))) == 0) || status != 0 && len(found) == 0 {
		return report, fmt.Errorf("%w: status %d", errStatus, status)
	}
	if typesInJavaScript(request, found) {
		return checkTyped(ctx, request, surface, compiler)
	}
	return verdict(ctx, request, devices, known, surface, found), nil
}

// typesInJavaScript says that the compiler refused a script given as JavaScript for syntax that only TypeScript has: a type annotation
// (TS8010), an assertion (TS8016), an interface (TS8006) and their like.
func typesInJavaScript(request *Request, found []finding) bool {
	return request.Lang != "ts" && slices.ContainsFunc(found, func(f finding) bool { return f.code >= 8002 && f.code <= 8017 || f.code == 8037 })
}

// checkTyped checks the script as the TypeScript it is.
func checkTyped(ctx context.Context, request *Request, surface *Surface, compiler Compiler) (Report, error) {
	typed := *request
	typed.Lang = "ts"
	report, err := check(ctx, &typed, surface, compiler)
	report.Lang = typed.Lang
	return report, err
}

// runCold writes files in a new check folder and runs the compiler on them with args.
func runCold(ctx context.Context, compiler Compiler, files map[string]string, args []string) (output []byte, status int, err error) {
	stages, began := StagesOf(ctx), time.Now()
	folder, err := os.MkdirTemp(os.Getenv("XDG_RUNTIME_DIR"), CheckFolderPrefix+"*")
	if err != nil {
		return nil, 0, fmt.Errorf("make the check folder: %w", err)
	}
	defer func() { err = errors.Join(err, os.RemoveAll(folder)) }()
	for _, name := range scriptFiles {
		content, given := files[name]
		if !given {
			continue
		}
		if writeErr := os.WriteFile(filepath.Join(folder, name), []byte(content), 0o600); writeErr != nil {
			return nil, 0, fmt.Errorf("write the check folder: %w", writeErr)
		}
		args = append(args, name)
	}
	stages.Since("folder", began)
	bounded, cancel := context.WithTimeout(ctx, Wall)
	defer cancel()
	output, status, err = compiler.Run(bounded, folder, args)
	if err != nil {
		return nil, 0, fmt.Errorf("run the checker: %w", err)
	}
	return output, status, nil
}

// verdict classifies what the compiler found.
func verdict(ctx context.Context, request *Request, devices []string, known bool, surface *Surface, found []finding) Report {
	defer StagesOf(ctx).Since("classify", time.Now())
	refusals, warnings := newScript(request.Script, request.Lang, devices, known, surface).classify(found)
	report := Report{Verdict: Passed, Diagnostics: head(refusals, maxRefusals), Warnings: head(warnings, maxWarnings)}
	if len(refusals) > 0 {
		report.Verdict = Refused
	}
	return report
}

// sessionDeclarations is session.d.ts.
func sessionDeclarations(devices []string, known bool) string {
	if !known {
		return codemode.DeviceNameDeclaration(nil) + "\n"
	}
	return codemode.DeviceNameDeclaration(&devices) + "\n"
}

func head(values []Diagnostic, n int) []Diagnostic {
	if len(values) > n {
		return values[:n]
	}
	return values
}

type refusal struct {
	Error       string       `json:"error"`
	Message     string       `json:"message"`
	Hint        string       `json:"hint"`               // no command mends a script
	Accepted    string       `json:"accepted,omitempty"` // the signature the first refused line meant
	Typecheck   Verdict      `json:"typecheck"`
	Diagnostics []Diagnostic `json:"diagnostics"`
	Warnings    []Diagnostic `json:"warnings,omitempty"`
}

type annotation struct {
	Typecheck Verdict      `json:"typecheck,omitempty"`
	Reason    string       `json:"typecheck_reason,omitempty"`
	Warnings  []Diagnostic `json:"warnings,omitempty"`
}

// Broker is the report as the script broker reads it: {"refused": the failed run's fields} or {"reply": what the run's
// reply gains}.
func (r *Report) Broker(lang string) ([]byte, error) {
	if r.Lang != "" {
		lang = r.Lang
	}
	var answer struct {
		Refused *refusal           `json:"refused,omitempty"`
		Reply   *annotation        `json:"reply,omitempty"`
		Stages  map[string]float64 `json:"stages_ms,omitempty"`
		Lang    string             `json:"lang,omitempty"`
	}
	answer.Lang, answer.Stages = r.Lang, r.Stages
	switch r.Verdict {
	case Refused:
		count := "1 type error"
		if len(r.Diagnostics) != 1 {
			count = fmt.Sprintf("%d type errors", len(r.Diagnostics))
		}
		message, accepted := count+", so nothing ran", ""
		if len(r.Diagnostics) > 0 {
			first := r.Diagnostics[0]
			message += fmt.Sprintf(": script.%s(%d,%d): %s", extension(lang), first.Line, first.Column, first.Message)
			if accepted = first.Accepted; accepted != "" {
				message = strings.TrimSuffix(message, ".") + ". Accepted: " + accepted
			}
			if strings.HasPrefix(first.DidYouMean, "frostline ") { // a method removed from Code Mode whose job a command does
				message = strings.TrimSuffix(message, ".") + ". It was removed from Code Mode: run `" + first.DidYouMean + "` in a shell"
			}
		}
		answer.Refused = &refusal{Error: "type", Message: message, Hint: fixHint, Accepted: accepted, Typecheck: Refused,
			Diagnostics: r.Diagnostics, Warnings: r.Warnings}
	case Passed:
		answer.Reply = &annotation{Warnings: r.Warnings}
	case Skipped, Unavailable:
		answer.Reply = &annotation{Typecheck: r.Verdict, Reason: r.Reason}
	}
	encoded, err := json.Marshal(answer)
	if err != nil {
		return nil, fmt.Errorf("encode the check's answer: %w", err)
	}
	return encoded, nil
}

func extension(lang string) string {
	if lang == "ts" {
		return "ts"
	}
	return "js"
}
