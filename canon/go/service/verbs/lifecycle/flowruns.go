package lifecycleverbs

import (
	"archive/tar"
	"bytes"
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"path"
	"slices"
	"strings"
	"time"

	"frostline/domain/flowplan"
	"frostline/ports"
	"frostline/schema"
)

// flowKeepMax is the most a flow's folder may be, as a tar, for its run to be kept (up --state replays it) or cut (--until).
const flowKeepMax = 16 << 20

// flowRun is a kept flow run: what `up --state RUN:STATE` reads to reach one of its states (the document of ports.FlowRunStore).
type flowRun struct {
	tree *flowTree       // the run's flow folder, once read back
	ID   ports.FlowRunID `json:"id"`
	// File and Root are the flow file and the folder it was sent with, as the caller named them (the engine's argument words).
	File string `json:"file"`
	Root string `json:"root"`
	// App is the --app the run named ("" for the app that was running), AppID its --app-id.
	App   string `json:"app,omitempty"`
	AppID string `json:"app_id,omitempty"`
	// By is the agent session that ran it ("" for a call made outside one): another agent session's call never reaches it.
	By string `json:"by,omitempty"`
	// Device is the device it ran on: a call through a token pinned to a device replays only that device's runs.
	Device string `json:"device,omitempty"`
	// Build is the build the run ended on, as its device's record named it (none: a run kept by an older core). No tree is kept
	// for it: its copy goes with the others.
	Build   ownBuild         `json:"build,omitzero"`
	States  []flowplan.State `json:"states"`
	Steps   int              `json:"steps"`
	Created float64          `json:"created"`
}

// answer is the run as the flow's answer names it.
func (r *flowRun) answer() map[string]any {
	states := make([]map[string]any, 0, len(r.States))
	for _, s := range r.States {
		row := map[string]any{"id": s.ID, "step": s.Step}
		if len(s.Labels) > 0 {
			row["labels"] = s.Labels
		}
		states = append(states, row)
	}
	return map[string]any{"id": r.ID, "steps": r.Steps, "states": states}
}

// flowTree is a flow's folder held in memory: the tar the caller sent, read once through its descriptor.
type flowTree struct {
	file string // the flow file's name in the tar
	tar  []byte
}

var errFlowFile = errors.New("the flow file is not in the folder it was sent with")

// readFlowTree reads the caller's tar (at most flowKeepMax bytes) and finds the flow file in it.
func readFlowTree(copyTree func(io.Writer, int64) (int64, error), file, root string) (*flowTree, error) {
	var buf bytes.Buffer
	if _, err := copyTree(&buf, flowKeepMax); err != nil {
		return nil, fmt.Errorf("read the flow's folder: %w", err)
	}
	rel := strings.TrimPrefix(strings.TrimPrefix(file, strings.TrimSuffix(root, "/")), "/")
	if rel == "" || rel == file {
		return nil, errFlowFile
	}
	return &flowTree{tar: buf.Bytes(), file: rel}, nil
}

// text is the flow file's text.
func (t *flowTree) text() (string, error) {
	r := tar.NewReader(bytes.NewReader(t.tar))
	for {
		head, err := r.Next()
		if errors.Is(err, io.EOF) {
			return "", errFlowFile
		}
		if err != nil {
			return "", fmt.Errorf("read the flow's folder: %w", err)
		}
		if path.Clean(strings.TrimPrefix(head.Name, "./")) == t.file && head.Typeflag == tar.TypeReg {
			body, readErr := io.ReadAll(io.LimitReader(r, flowKeepMax))
			if readErr != nil {
				return "", fmt.Errorf("read the flow file: %w", readErr)
			}
			return string(body), nil
		}
	}
}

// with is the folder with the flow file's text replaced.
func (t *flowTree) with(text string) ([]byte, error) {
	var out bytes.Buffer
	w := tar.NewWriter(&out)
	r := tar.NewReader(bytes.NewReader(t.tar))
	for {
		head, err := r.Next()
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			return nil, fmt.Errorf("read the flow's folder: %w", err)
		}
		var body io.Reader = r
		if path.Clean(strings.TrimPrefix(head.Name, "./")) == t.file && head.Typeflag == tar.TypeReg {
			head.Size, body = int64(len(text)), strings.NewReader(text)
		}
		if err = w.WriteHeader(head); err != nil {
			return nil, fmt.Errorf("write the flow's folder: %w", err)
		}
		if _, err = io.Copy(w, body); err != nil {
			return nil, fmt.Errorf("write the flow's folder: %w", err)
		}
	}
	if err := w.Close(); err != nil {
		return nil, fmt.Errorf("write the flow's folder: %w", err)
	}
	return out.Bytes(), nil
}

// cut is the folder with the flow file cut after step n (dropLaunch: and its leading plain launchApp left out), and whether the
// launch was left out.
func (t *flowTree) cut(plan *flowplan.Plan, n int, dropLaunch bool) ([]byte, bool, error) {
	text, dropped := plan.Cut(n, dropLaunch)
	out, err := t.with(text)
	return out, dropped, err
}

// copier hands a held tar to the engine's folder as the caller's descriptor would.
func copier(tree []byte) func(io.Writer, int64) (int64, error) {
	return func(dst io.Writer, limit int64) (int64, error) {
		if int64(len(tree)) > limit {
			return 0, errors.New("the flow's folder is over its limit")
		}
		n, err := dst.Write(tree)
		return int64(n), err //nolint:wrapcheck // the engine's folder copy names it
	}
}

// newFlowRunID is a fresh run id: 12 hex digits.
func newFlowRunID() ports.FlowRunID {
	var b [6]byte
	_, _ = rand.Read(b[:])
	return ports.FlowRunID(hex.EncodeToString(b[:]))
}

// keepFlowRun keeps a run the engine started; a run that cannot be kept is only logged (the flow's own answer stands).
func keepFlowRun(ctx context.Context, store ports.FlowRunStore, run *flowRun, tree []byte) bool {
	doc, err := json.Marshal(run)
	if err == nil {
		err = store.PutFlowRun(context.WithoutCancel(ctx), run.ID, doc, tree)
	}
	if err != nil {
		slog.Warn("flow: the run could not be kept", "err", err)
		return false
	}
	return true
}

// untilStep is the step --until names in plan: a state's id or a step number; a usage message when it names none.
func untilStep(plan *flowplan.Plan, until string) (flowplan.State, string) {
	st, err := plan.Find(until)
	if err != nil {
		ids := []string{}
		for _, s := range plan.States() {
			ids = append(ids, s.ID)
		}
		return st, fmt.Sprintf("--until %s: the flow declares no such state and has no such step (states: %s; steps: 1 to %d)",
			until, strings.Join(ids, ", "), len(plan.Steps))
	}
	return st, ""
}

// withoutUntil is the engine's argument words without --until, which the core has carried out by cutting the flow.
func withoutUntil(argv []string) []string {
	out := make([]string, 0, len(argv))
	for i := 0; i < len(argv); i++ {
		switch {
		case argv[i] == "--until":
			i++
		case strings.HasPrefix(argv[i], "--until="):
		default:
			out = append(out, argv[i])
		}
	}
	return out
}

// jsonTail holds a JSON answer to add the kept run to it: at most flowAnswerMax bytes, else what came is passed on as it is.
type jsonTail struct {
	dst  io.Writer
	buf  bytes.Buffer
	over bool
}

const flowAnswerMax = 8 << 20

func (j *jsonTail) Write(p []byte) (int, error) {
	if j.over {
		return j.dst.Write(p) //nolint:wrapcheck // the caller's own stream
	}
	if j.buf.Len()+len(p) > flowAnswerMax {
		j.over = true
		if _, err := j.dst.Write(j.buf.Bytes()); err != nil {
			return 0, err //nolint:wrapcheck // the caller's own stream
		}
		j.buf.Reset()
		return j.dst.Write(p) //nolint:wrapcheck // the caller's own stream
	}
	return j.buf.Write(p) //nolint:wrapcheck // a buffer
}

// flush writes the held answer, with flow_run added when it is one JSON object.
func (j *jsonTail) flush(run map[string]any) error {
	if j.over || j.buf.Len() == 0 {
		return nil
	}
	held := bytes.TrimSpace(j.buf.Bytes())
	var obj map[string]json.RawMessage
	if run != nil && json.Unmarshal(held, &obj) == nil && obj != nil {
		if raw, err := json.Marshal(run); err == nil {
			obj["flow_run"] = raw
			if out, merr := json.Marshal(obj); merr == nil {
				_, err = j.dst.Write(append(out, '\n'))
				return err //nolint:wrapcheck // the caller's own stream
			}
		}
	}
	_, err := j.dst.Write(j.buf.Bytes())
	return err //nolint:wrapcheck // the caller's own stream
}

// flowRunLine is the human line that names a kept run.
func flowRunLine(run *flowRun) string {
	ids := []string{}
	for _, s := range run.States {
		ids = append(ids, s.ID)
	}
	line := fmt.Sprintf("  Run         %s   frostline up --state %s:STATE", run.ID, run.ID)
	if len(ids) > 0 {
		line += "   (states: " + strings.Join(ids, ", ") + ")"
	}
	return line + "\n"
}

// flowRunOf is a kept run's record for the call's arguments.
func flowRunOf(args *schema.TestFlowArgs, by, device string, plan *flowplan.Plan, now time.Time) *flowRun {
	return &flowRun{ID: newFlowRunID(), File: deref0(args.File), Root: deref0(args.FlowRoot), App: deref0(args.App), AppID: deref0(args.AppId),
		By: by, Device: device, States: slices.Clip(plan.States()), Steps: len(plan.Steps), Created: unixSeconds(now)}
}
