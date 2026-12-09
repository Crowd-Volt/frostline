package pyruntime

import (
	"archive/tar"
	"context"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path"
	"path/filepath"
	"strings"
	"syscall"

	"frostline/ports"
)

// Limits of the folder a flow brings and of what it leaves behind.
const (
	flowTreeBytes   = 64 << 20
	flowTreeEntries = 10_000
	flowTreeDepth   = 32
	flowOutBytes    = 1 << 30
	flowOutEntries  = 50_000
	flowPictureMax  = 64 << 20
)

var (
	errFlowSkipped = errors.New("not a file of the engine's")
	errFlowTree    = errors.New("the flow's folder is not plain folders and files within the limits")
	errFlowOutput  = errors.New("the flow's output is not a bounded tree of plain files")
)

// Flows is ports.FlowRuns over the Python CLI's `flow`: one process per call, in a private run folder the core made. The folder
// holds the caller's files (flow/), what the caller asked back (output/, failure.png) and nothing else the call keeps.
type Flows struct {
	CLI  *Runner
	Work ports.Workspace // makes the private folder the CLI's core-only binding reads
}

var _ ports.FlowRuns = Flows{}

// Run implements ports.FlowRuns. Every failure of its own is a *ports.PrivateError: its detail names the run folder, which is the
// core's private one, so the verb answers only what failed.
func (f Flows) Run(ctx context.Context, s *ports.FlowStep) (ports.FlowRan, error) {
	work, err := f.Work.Scratch(ports.ScratchArchive)
	if work != "" {
		defer func() { _ = os.RemoveAll(work) }()
	}
	if err != nil {
		return ports.FlowRan{}, private("the flow's folder could not be made", err)
	}
	if unpackErr := unpackFlowTree(ctx, s.Tree, work); unpackErr != nil {
		what := "the flow's folder could not be unpacked"
		if errors.Is(unpackErr, errFlowTree) {
			what = errFlowTree.Error()
		}
		return ports.FlowRan{}, private(what, unpackErr)
	}
	argv := []string{}
	if s.RunOwnerOnly {
		argv = append(argv, "--run-owner-only") // the step answers as a Code Mode run's (IN_RUN); device custody is the core's (service/custody.go)
	}
	if s.Device != "" {
		argv = append(argv, "--device", s.Device)
	}
	argv = append(append(argv, "test"), s.Args...) // the canonical words start with the action: flow
	res, runErr := f.CLI.Run(ctx, &Request{Stdin: s.Stdin, Stdout: s.Stdout, Stderr: s.Stderr, Env: s.Env, Argv: argv,
		IODir: work, Output: s.Output, Cols: s.Cols, Commit: s.Commit})
	if errors.Is(runErr, ErrNotCommitted) {
		return ports.FlowRan{}, ports.ErrFlowNotCommitted
	}
	ran := ports.FlowRan{Code: res.Code, Started: res.Started}
	if !res.Started {
		return ran, private("the flow's engine could not be started", runErr)
	}
	runErr = private("the flow's engine did not answer in full", runErr)
	if ctx.Err() != nil {
		return ran, runErr
	}
	// What the engine left is the caller's, whether the flow passed, failed a step or died: the evidence of a failure is the point.
	if s.WantOutput {
		if ran.Output, ran.OutputSize, err = packFlowOutput(ctx, filepath.Join(work, "output")); err != nil {
			return ran, errors.Join(runErr, private("the flow's output could not be taken", err))
		}
	}
	if s.WantPicture {
		if ran.Picture, ran.PictureSize, err = openFlowPicture(filepath.Join(work, "failure.png")); err != nil {
			return ran, errors.Join(runErr, private("the failure picture could not be taken", errors.Join(closeAll(ran.Output), err)))
		}
	}
	return ran, runErr
}

// private is err with what failed in the caller's words (nil for nil).
func private(what string, err error) error {
	if err == nil {
		return nil
	}
	return &ports.PrivateError{What: what, Err: err}
}

func closeAll(files ...*os.File) error {
	var err error
	for _, file := range files {
		if file != nil {
			err = errors.Join(err, file.Close())
		}
	}
	return err
}

// flowTarBytes is the most the caller's tar may be: the files within their limit and a header block or two for each entry.
const flowTarBytes = flowTreeBytes + flowTreeEntries*1536

// unpackFlowTree takes the caller's tar into the run folder first, so the descriptor it came on cannot change what is read, then
// unpacks the copy to flow/.
func unpackFlowTree(ctx context.Context, copyTree func(io.Writer, int64) (int64, error), work string) error {
	if copyTree == nil {
		return errFlowTree
	}
	name := filepath.Join(work, "source.tar")
	file, err := os.OpenFile(name, os.O_RDWR|os.O_CREATE|os.O_EXCL|syscall.O_NOFOLLOW, 0o600) //nolint:gosec // a fixed name in the call's private folder
	if err != nil {
		return fmt.Errorf("create the flow's archive: %w", err)
	}
	defer func() { _ = file.Close() }()
	if _, err = copyTree(file, flowTarBytes); err != nil {
		return fmt.Errorf("%w: %w", errFlowTree, err)
	}
	if _, err = file.Seek(0, io.SeekStart); err != nil {
		return fmt.Errorf("read the flow's archive: %w", err)
	}
	return extractFlowTree(ctx, file, filepath.Join(work, "flow"))
}

// extractFlowTree unpacks the caller's tar into dest, a new folder: plain folders and files only, each name below dest, nothing
// twice, within the limits. Everything is written owner-only, whatever the archive says.
func extractFlowTree(ctx context.Context, archive *os.File, dest string) error {
	if archive == nil {
		return errFlowTree
	}
	if err := os.Mkdir(dest, 0o700); err != nil {
		return fmt.Errorf("create the flow folder: %w", err)
	}
	root, err := os.OpenRoot(dest)
	if err != nil {
		return fmt.Errorf("open the flow folder: %w", err)
	}
	defer func() { _ = root.Close() }()
	reader := tar.NewReader(&ctxReader{ctx: ctx, r: archive})
	entries, total := 0, int64(0)
	known := map[string]bool{} // every folder made, by an entry of its own or as a parent: each one counts against the limit
	made := func(folder string) bool {
		for ; folder != "." && !known[folder]; folder = path.Dir(folder) {
			known[folder] = true
			if entries++; entries > flowTreeEntries {
				return false
			}
		}
		return true
	}
	for {
		head, nextErr := reader.Next()
		if errors.Is(nextErr, io.EOF) {
			return nil
		}
		if nextErr != nil {
			return fmt.Errorf("%w: %w", errFlowTree, nextErr)
		}
		name := strings.TrimSuffix(head.Name, "/")
		if !flowName(name) || strings.Count(name, "/") >= flowTreeDepth {
			return errFlowTree
		}
		switch head.Typeflag {
		case tar.TypeDir:
			if !made(name) {
				return errFlowTree
			}
			if mkErr := root.MkdirAll(name, 0o700); mkErr != nil {
				return fmt.Errorf("%w: %w", errFlowTree, mkErr)
			}
		case tar.TypeReg:
			if total += head.Size; head.Size < 0 || total > flowTreeBytes {
				return errFlowTree
			}
			if entries++; entries > flowTreeEntries || !made(path.Dir(name)) {
				return errFlowTree
			}
			if parent := path.Dir(name); parent != "." {
				if mkErr := root.MkdirAll(parent, 0o700); mkErr != nil {
					return fmt.Errorf("%w: %w", errFlowTree, mkErr)
				}
			}
			if writeErr := writeFlowFile(root, name, reader, head.Size); writeErr != nil {
				return writeErr
			}
		default:
			return errFlowTree
		}
	}
}

// flowName is a name that stays below the folder it is unpacked into and is written once as it stands.
func flowName(name string) bool {
	return name != "" && name == path.Clean(name) && filepath.IsLocal(name) && !strings.ContainsAny(name, "\\\x00")
}

func writeFlowFile(root *os.Root, name string, from io.Reader, size int64) error {
	file, err := root.OpenFile(name, os.O_WRONLY|os.O_CREATE|os.O_EXCL|syscall.O_NOFOLLOW, 0o600)
	if err != nil {
		return fmt.Errorf("%w: %w", errFlowTree, err)
	}
	_, copyErr := io.CopyN(file, from, size)
	if err = errors.Join(copyErr, file.Close()); err != nil {
		return fmt.Errorf("%w: %w", errFlowTree, err)
	}
	return nil
}

type ctxReader struct {
	ctx context.Context
	r   io.Reader
}

func (c *ctxReader) Read(p []byte) (int, error) {
	if err := c.ctx.Err(); err != nil {
		return 0, fmt.Errorf("transfer cancelled: %w", err)
	}
	return c.r.Read(p) //nolint:wrapcheck // io.EOF must reach tar.Reader as it is
}

// packFlowOutput is the engine's output folder as a nameless tar, or nothing when the engine made none or left it empty. Only
// plain folders and files the service's own account owns go into it; a link or anything else is left out.
func packFlowOutput(ctx context.Context, dir string) (*os.File, int64, error) {
	root, err := os.OpenRoot(dir)
	if errors.Is(err, os.ErrNotExist) {
		return nil, 0, nil
	}
	if err != nil {
		return nil, 0, fmt.Errorf("%w: %w", errFlowOutput, err)
	}
	defer func() { _ = root.Close() }()
	out, err := os.CreateTemp(filepath.Dir(dir), ".out-*.tar")
	if err != nil {
		return nil, 0, fmt.Errorf("create the flow's output archive: %w", err)
	}
	reader, openErr := os.Open(out.Name())
	unlinkErr := os.Remove(out.Name())
	if err = errors.Join(openErr, unlinkErr); err != nil {
		_ = out.Close()
		_ = closeAll(reader)
		return nil, 0, fmt.Errorf("create the flow's output archive: %w", err)
	}
	writer := tar.NewWriter(&limitedWriter{w: out, left: flowOutBytes})
	count, packed := 0, false
	walkErr := fs.WalkDir(root.FS(), ".", func(name string, entry fs.DirEntry, walkErr error) error {
		if walkErr != nil || name == "." {
			return walkErr
		}
		if ctxErr := ctx.Err(); ctxErr != nil {
			return fmt.Errorf("transfer cancelled: %w", ctxErr)
		}
		if count++; count > flowOutEntries || strings.Count(name, "/") >= flowTreeDepth {
			return errFlowOutput
		}
		switch {
		case entry.IsDir():
			packed = true
			return writer.WriteHeader(&tar.Header{Name: name + "/", Typeflag: tar.TypeDir, Mode: 0o755})
		case entry.Type().IsRegular():
			if packErr := packFlowFile(ctx, root, writer, name); !errors.Is(packErr, errFlowSkipped) {
				packed = true
				return packErr
			}
		}
		return nil
	})
	closeErr := errors.Join(writer.Close(), out.Close())
	size := int64(0)
	if st, statErr := reader.Stat(); statErr == nil {
		size = st.Size()
	}
	if err = errors.Join(walkErr, closeErr); err != nil || !packed {
		_ = reader.Close()
		return nil, 0, err
	}
	return reader, size, nil
}

func packFlowFile(ctx context.Context, root *os.Root, writer *tar.Writer, name string) error {
	file, err := root.OpenFile(name, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return fmt.Errorf("%w: %w", errFlowOutput, err)
	}
	defer func() { _ = file.Close() }()
	st, err := file.Stat()
	if err != nil || !st.Mode().IsRegular() || st.Size() > flowOutBytes {
		return errFlowOutput
	}
	if owner, ok := st.Sys().(*syscall.Stat_t); !ok || owner.Nlink != 1 || int(owner.Uid) != os.Geteuid() {
		return errFlowSkipped // not the engine's own plain file: left out
	}
	mode := int64(0o644)
	if st.Mode().Perm()&0o111 != 0 {
		mode = 0o755
	}
	if err = writer.WriteHeader(&tar.Header{Name: name, Typeflag: tar.TypeReg, Size: st.Size(), Mode: mode}); err != nil {
		return fmt.Errorf("%w: %w", errFlowOutput, err)
	}
	if _, err = io.CopyN(writer, &ctxReader{ctx: ctx, r: file}, st.Size()); err != nil {
		return fmt.Errorf("%w: %w", errFlowOutput, err)
	}
	return nil
}

type limitedWriter struct {
	w    io.Writer
	left int64
}

func (l *limitedWriter) Write(p []byte) (int, error) {
	if int64(len(p)) > l.left {
		return 0, errFlowOutput
	}
	n, err := l.w.Write(p)
	l.left -= int64(n)
	return n, err //nolint:wrapcheck // the writer's own error, as io.Writer wants it
}

// openFlowPicture is the failure picture the engine wrote, or nothing when it wrote none.
func openFlowPicture(name string) (*os.File, int64, error) {
	file, err := os.OpenFile(name, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0) //nolint:gosec // a fixed name in the call's private folder
	if errors.Is(err, os.ErrNotExist) {
		return nil, 0, nil
	}
	if err != nil {
		return nil, 0, fmt.Errorf("open the failure picture: %w", err)
	}
	st, err := file.Stat()
	if err != nil {
		_ = file.Close()
		return nil, 0, fmt.Errorf("inspect the failure picture: %w", err)
	}
	owner, ok := st.Sys().(*syscall.Stat_t)
	if !ok || !st.Mode().IsRegular() || st.Size() < 1 || st.Size() > flowPictureMax || owner.Nlink != 1 || int(owner.Uid) != os.Geteuid() {
		_ = file.Close()
		return nil, 0, nil // not a picture the caller can have: the report still names the step that failed
	}
	return file, st.Size(), nil
}
