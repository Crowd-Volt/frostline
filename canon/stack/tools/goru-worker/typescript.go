package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"regexp"
	"strconv"
	"strings"
	"sync/atomic"
	"time"

	"github.com/caffeineduck/goru/language/javascript"
	"github.com/evanw/esbuild/pkg/api"
)

type position struct {
	generated int
	line      int
	column    int
}

const (
	maxTSInput          = 64 << 10
	maxTSDelimiters     = 512
	maxTSResult         = 512 << 10
	tsTransformDeadline = 300 * time.Millisecond
)

type tsResult struct {
	Code  string
	Map   json.RawMessage
	Error string
}

func checkTSBudget(source string) error {
	if len(source) > maxTSInput {
		return errors.New("TypeScript source exceeds 64 KiB")
	}
	// Count opening delimiters even inside literals. This conservative preflight
	// stays linear and does not rely on the transformer's parser.
	openers := 0
	for i := 0; i < len(source); i++ {
		switch source[i] {
		case '(', '[', '{', '<':
			openers++
			if openers > maxTSDelimiters {
				return errors.New("TypeScript source exceeds the delimiter budget")
			}
		}
	}
	return nil
}

func stripTypeScript(source string) tsResult {
	result := api.Transform(source, api.TransformOptions{
		Loader: api.LoaderTS, Target: api.ESNext, Sourcefile: "<run>",
		Sourcemap: api.SourceMapExternal, SourcesContent: api.SourcesContentExclude,
	})
	if len(result.Errors) != 0 {
		first := result.Errors[0]
		if first.Location != nil {
			return tsResult{Error: fmt.Sprintf("<run>:%d:%d: %s", first.Location.Line, first.Location.Column+1, first.Text)}
		}
		return tsResult{Error: first.Text}
	}
	if len(result.Code)+len(result.Map) > maxTSResult/4 {
		return tsResult{Error: "TypeScript transform exceeds the output budget"}
	}
	return tsResult{Code: string(result.Code), Map: result.Map}
}

// transformTS is the transform prepareSource runs (a test replaces it).
var transformTS = stripTypeScript

// mustRetire is set when a transform outlived its deadline: its goroutine cannot
// be stopped, so the worker retires after the run instead of serving again.
var mustRetire atomic.Bool

// prepareSource strips TypeScript types inside the worker itself, under the
// worker's containment (security review finding 3): no subprocess, no exec. The
// pinned esbuild Transform is string to string with an empty mock filesystem.
func prepareSource(ctx context.Context, source, language string) (string, [][]position, error) {
	switch language {
	case "", "js":
		return source, nil, nil
	case "ts":
	default:
		return "", nil, fmt.Errorf("unsupported language %q", language)
	}
	if err := checkTSBudget(source); err != nil {
		return "", nil, err
	}
	ctx, cancel := context.WithTimeout(ctx, tsTransformDeadline)
	defer cancel()
	done := make(chan tsResult, 1)
	go func() {
		defer func() {
			if recover() != nil {
				done <- tsResult{Error: "TypeScript transform failed"}
			}
		}()
		done <- transformTS(source)
	}()
	var result tsResult
	select {
	case result = <-done:
	case <-ctx.Done():
		mustRetire.Store(true)
		return "", nil, fmt.Errorf("TypeScript transform stopped: %w", ctx.Err())
	}
	if result.Error != "" {
		return "", nil, errors.New(result.Error)
	}
	positions, err := decodePositions(result.Map)
	return result.Code, positions, err
}

func decodePositions(source []byte) ([][]position, error) {
	var sourceMap struct{ Mappings string }
	if err := json.Unmarshal(source, &sourceMap); err != nil {
		return nil, fmt.Errorf("decode TypeScript source map: %w", err)
	}
	return parseMappings(sourceMap.Mappings)
}

const base64VLQ = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"

func parseMappings(mappings string) ([][]position, error) {
	lines := strings.Split(mappings, ";")
	positions := make([][]position, len(lines))
	originalLine, originalColumn := 0, 0
	for line, mapping := range lines {
		generated := 0
		for _, segment := range strings.Split(mapping, ",") {
			var values [5]int
			count, value, shift := 0, 0, 0
			for _, ch := range segment {
				digit := strings.IndexRune(base64VLQ, ch)
				if digit < 0 || count == len(values) || shift > 25 {
					return nil, errors.New("invalid TypeScript source map segment")
				}
				value |= (digit & 31) << shift
				if digit >= 32 {
					shift += 5
					continue
				}
				values[count] = value >> 1
				if value&1 != 0 {
					values[count] = -values[count]
				}
				count++
				value, shift = 0, 0
			}
			generated += values[0]
			if count == 4 || count == 5 {
				originalLine += values[2]
				originalColumn += values[3]
				positions[line] = append(positions[line], position{generated, originalLine + 1, originalColumn + 1})
			}
		}
	}
	return positions, nil
}

// The script is evaluated by the prelude's direct eval (lockdown.go), so QuickJS names its frames <input> and the eval's own
// top level <eval>; the prelude's frames stay <cmdline>.
var (
	stackPosition = regexp.MustCompile(`<input>:(\d+)(?::(\d+))?`)
	stackLine     = regexp.MustCompile(`(?m)^ *at [^\n]*\(<cmdline>:(\d+)(?::\d+)?\)\n?`)
)

// bootLine is the line of the prelude's boot in the worker's source (its last __flBoot), the one that asks for the run and
// evaluates it. A prelude can end with a newline or a comment: the line is where the boot is, not the source's last.
func bootLine(prelude string) int {
	wrapped := javascript.New().WrapCode(prelude)
	at := strings.LastIndex(wrapped, "__flBoot")
	if at < 0 {
		return 0
	}
	return strings.Count(wrapped[:at], "\n") + 1
}

// mapStack maps the script's frames to <run>:LINE:COLUMN (through the TypeScript positions when there are any), names the
// script's top level as a function's (<anonymous>, as when the script was part of the prelude's source), and drops the frames
// of the prelude's boot line, which are the worker's, not the script's. When the script has a frame of its own, the prelude's
// frames go too: a failed call's FrostlineError read "at FrostlineError (<cmdline>:447:27)", "at checked", "at send", "at
// invoke", "at method" above the script's one line (onboarding audit 12-16); only a stack with no frame of the script keeps them,
// so a fault inside the prelude still says where.
func mapStack(output string, boot int, positions [][]position) string {
	scripts := strings.Contains(output, "(<input>:")
	output = stackLine.ReplaceAllStringFunc(output, func(frame string) string {
		if line, _ := strconv.Atoi(stackLine.FindStringSubmatch(frame)[1]); line == boot || scripts {
			return ""
		}
		return frame
	})
	output = strings.ReplaceAll(output, "at <eval> (<input>:", "at <anonymous> (<input>:")
	return stackPosition.ReplaceAllStringFunc(output, func(location string) string {
		parts := stackPosition.FindStringSubmatch(location)
		line, _ := strconv.Atoi(parts[1])
		column, _ := strconv.Atoi(parts[2])
		if line <= 0 {
			return location
		}
		if positions != nil {
			if line > len(positions) || len(positions[line-1]) == 0 {
				return location
			}
			row := positions[line-1]
			best := row[0]
			for _, pos := range row {
				if pos.generated >= column {
					break
				}
				best = pos
			}
			line, column = best.line, best.column
		}
		if column == 0 {
			return fmt.Sprintf("<run>:%d", line)
		}
		return fmt.Sprintf("<run>:%d:%d", line, column)
	})
}
