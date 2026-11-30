package hostfacts

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"syscall"
	"time"

	"frostline/adapters/pyruntime"
	"frostline/domain/observe"
	"frostline/ports"
)

// OCR reads the text drawn on a frame with Tesseract, as Python's frostline_ocr.read does for the CLI the core serves: the engine
// on the wrapper's PATH (pyruntime.SecurePath), else the state's own copy (STATE/ocr), fetched there on first use; the frame's two
// images (domain/observe OCRImages) each read with page segmentations 3 and 11, four passes in parallel, 20 s each; their words
// merged into lines (OCRLines). FROSTLINE_OCR_HOME never reaches that CLI (the service refuses it from a caller's environment and
// the wrapper does not set it), so it is not looked at here either.
type OCR struct {
	run     func(ctx context.Context, cmd *toolCmd) (toolResult, error)
	home    string
	path    string
	timeout time.Duration
}

// NewOCR is the OCR of the state folder state.
func NewOCR(state string) *OCR {
	return &OCR{home: filepath.Join(state, "ocr"), path: pyruntime.SecurePath, timeout: 20 * time.Second, run: runTool}
}

var _ ports.TextReader = (*OCR)(nil)

// errNoOCREngine is a host with no Tesseract and no fetched copy, when fetching is off.
var errNoOCREngine = errors.New("no OCR engine: put tesseract on PATH, or let the first OCR call fetch it") //nolint:gochecknoglobals // a sentinel

// toolCmd is one run of a host tool: the program, its arguments and environment, and the folder it runs in (empty: ours).
type toolCmd struct {
	Bin  string
	Dir  string
	Args []string
	Env  []string
}

// toolResult is what a tool printed and its exit status.
type toolResult struct {
	Stdout, Stderr string
	Code           int
}

// runTool runs a host tool to the end; an exit status is a result, not an error.
func runTool(ctx context.Context, c *toolCmd) (toolResult, error) {
	cmd := exec.CommandContext(ctx, c.Bin, c.Args...) //nolint:gosec // a host tool found on the secure PATH or in the state's own copy
	cmd.Env, cmd.Dir = c.Env, c.Dir
	var stdout, stderr bytes.Buffer
	cmd.Stdout, cmd.Stderr = &stdout, &stderr
	err := cmd.Run()
	if ctx.Err() != nil {
		return toolResult{}, fmt.Errorf("%s: %w", filepath.Base(c.Bin), ctx.Err())
	}
	var exit *exec.ExitError
	if errors.As(err, &exit) {
		return toolResult{Stdout: stdout.String(), Stderr: stderr.String(), Code: exit.ExitCode()}, nil
	}
	if err != nil {
		return toolResult{}, fmt.Errorf("%s: %w", filepath.Base(c.Bin), err)
	}
	return toolResult{Stdout: stdout.String(), Stderr: stderr.String()}, nil
}

// ocrEngine is a Tesseract to run: the program, its environment, and where it was found (PATH or fetched).
type ocrEngine struct {
	bin, from string
	env       []string
}

// ReadText reads the frame's lines of text. fetch lets the first call fetch the engine into the state; note gets that line.
func (o *OCR) ReadText(ctx context.Context, frame ports.Pixels, fetch bool, note io.Writer) ([]observe.OCRLine, error) {
	if frame.Width <= 0 || frame.Height <= 0 || len(frame.RGBA) != frame.Width*frame.Height*4 {
		return nil, errors.New("ocr: no framebuffer")
	}
	eng, ok := o.engine()
	if !ok {
		if !fetch {
			return nil, errNoOCREngine
		}
		var err error
		if eng, err = o.fetch(ctx, note); err != nil {
			return nil, err
		}
	}
	dir, err := os.MkdirTemp("", "frostline-ocr-")
	if err != nil {
		return nil, fmt.Errorf("ocr: %w", err)
	}
	defer func() { _ = os.RemoveAll(dir) }()
	type job struct {
		path, tag string
		psm       int
	}
	var jobs []job
	for _, im := range observe.OCRImages(frame.RGBA, frame.Width, frame.Height) {
		path := filepath.Join(dir, im.Tag+".pgm")
		if err = os.WriteFile(path, im.PGM(), 0o600); err != nil {
			return nil, fmt.Errorf("ocr: %w", err)
		}
		for _, psm := range observe.OCRPSMs() {
			jobs = append(jobs, job{path: path, psm: psm, tag: fmt.Sprintf("%s%d", im.Tag, psm)})
		}
	}
	passes, errs := make([]observe.OCRPass, len(jobs)), make([]error, len(jobs))
	env := withEnv(eng.env, "OMP_THREAD_LIMIT", "1")
	var wg sync.WaitGroup
	for i, j := range jobs {
		wg.Go(func() {
			passCtx, cancel := context.WithTimeout(ctx, o.timeout)
			defer cancel()
			res, runErr := o.run(passCtx, &toolCmd{Bin: eng.bin, Args: observe.TesseractArgs(j.path, j.psm), Env: env})
			switch {
			case runErr != nil:
				errs[i] = runErr
			case res.Code != 0:
				tail := strings.TrimSpace(res.Stderr)
				errs[i] = fmt.Errorf("tesseract exit %d: %s", res.Code, tail[max(0, len(tail)-300):])
			default:
				passes[i] = observe.OCRPass{Tag: j.tag, TSV: res.Stdout}
			}
		})
	}
	wg.Wait()
	if err = errors.Join(errs...); err != nil {
		return nil, fmt.Errorf("ocr failed: %w", err)
	}
	lines, err := observe.OCRLines(passes)
	if err != nil {
		return nil, fmt.Errorf("ocr: %w", err)
	}
	return lines, nil
}

// engine is Tesseract on the PATH, else the state's fetched copy.
func (o *OCR) engine() (ocrEngine, bool) {
	if bin, ok := lookTool(o.path, "tesseract"); ok {
		return ocrEngine{bin: bin, from: "PATH", env: os.Environ()}, true
	}
	return ocrHomeEngine(o.home)
}

// lookTool is shutil.which over path: the first entry holding an executable name that is not a folder.
func lookTool(path, name string) (string, bool) {
	for _, dir := range filepath.SplitList(path) {
		candidate := filepath.Join(dir, name)
		if info, err := os.Stat(candidate); err != nil || info.IsDir() {
			continue
		}
		if syscall.Access(candidate, 1) == nil {
			return candidate, true
		}
	}
	return "", false
}

// ocrHomeEngine is the Tesseract of an unpacked package root (Python's _home_engine): ROOT/usr/bin/tesseract with its libraries
// (ROOT/usr/lib/*-linux-gnu*, then ROOT/usr/lib, before any LD_LIBRARY_PATH of ours) and the last ROOT/usr/share/tesseract-ocr/*/
// tessdata.
func ocrHomeEngine(root string) (ocrEngine, bool) {
	if root == "" {
		return ocrEngine{}, false
	}
	exe := filepath.Join(root, "usr", "bin", "tesseract")
	if info, err := os.Stat(exe); err != nil || !info.Mode().IsRegular() {
		return ocrEngine{}, false
	}
	lib := filepath.Join(root, "usr", "lib")
	var libs []string
	if entries, err := os.ReadDir(lib); err == nil {
		for _, e := range entries {
			if p := filepath.Join(lib, e.Name()); strings.Contains(e.Name(), "-linux-gnu") && isDir(p) {
				libs = append(libs, p)
			}
		}
	}
	sort.Strings(libs)
	libs = append(libs, lib)
	if have := os.Getenv("LD_LIBRARY_PATH"); have != "" {
		libs = append(libs, have)
	}
	env := withEnv(os.Environ(), "LD_LIBRARY_PATH", strings.Join(libs, ":"))
	share := filepath.Join(root, "usr", "share", "tesseract-ocr")
	var data []string
	if entries, err := os.ReadDir(share); err == nil {
		for _, e := range entries {
			p := filepath.Join(share, e.Name(), "tessdata")
			if _, err := os.Stat(p); err == nil && isDir(filepath.Join(share, e.Name())) {
				data = append(data, p)
			}
		}
	}
	if len(data) > 0 {
		sort.Strings(data)
		env = withEnv(env, "TESSDATA_PREFIX", data[len(data)-1])
	}
	return ocrEngine{bin: exe, from: "fetched", env: env}, true
}

func isDir(path string) bool {
	info, err := os.Stat(path)
	if err != nil {
		return false
	}
	return info.IsDir()
}

// withEnv is env with name set to value (an earlier entry of that name dropped).
func withEnv(env []string, name, value string) []string {
	out := make([]string, 0, len(env)+1)
	for _, kv := range env {
		if !strings.HasPrefix(kv, name+"=") {
			out = append(out, kv)
		}
	}
	return append(out, name+"="+value)
}
