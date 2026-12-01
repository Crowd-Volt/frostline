package observeverbs

import (
	"archive/tar"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"os"
	"path"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/redact"
	"frostline/domain/report"
	"frostline/schema"
	"frostline/service"
)

// reportCall is one call of `report`: the logs verb's way to a run (the same grant checks, the same "last"), and a bundle of what
// the run left.
type reportCall struct {
	*logsCall
	opts reportOptions
	// unnamed says the caller named no run: the autopsy in the bundle then names the device's forwards that went down, as `autopsy`
	// without a run does.
	unnamed bool
}

type reportOptions struct {
	out     string
	secrets [][]byte
	maxMB   float64
	shots   int
}

// serveReport serves `frostline report`: one scrubbed, audited .tar.gz of the last session (or --run), written into --out as the
// caller. It never uploads.
func (v *Verbs) serveReport(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "report")
	args, ok := service.TypedArguments(c.Args).(*schema.ReportArgs)
	if !ok {
		return r.failed(fail("usage", "invalid report arguments")), nil
	}
	l := v.runCall(c, r)
	rc := &reportCall{logsCall: l, opts: reportOptions{out: deref(args.Out), maxMB: report.DefaultMaxMB, shots: 6}, unnamed: deref(args.Run) == ""}
	if args.MaxMb != nil {
		rc.opts.maxMB = *args.MaxMb
	}
	if args.Shots != nil {
		rc.opts.shots = int(min(*args.Shots, 1000))
	}
	if f := rc.limits(); f != nil {
		return r.failed(f), nil
	}
	reply, f := rc.answer(ctx, args)
	if f != nil {
		return r.failed(f), nil
	}
	return r.finish(reply), nil
}

// limits refuses the numbers no bundle can be built to.
func (rc *reportCall) limits() *service.Failure {
	o := rc.opts
	switch {
	case math.IsNaN(o.maxMB) || o.maxMB <= 0 || o.maxMB > report.HardMaxMB:
		return fail("usage", fmt.Sprintf("--max-mb is a size from above 0 to %g", report.HardMaxMB)).With("next", encode("frostline report --help"))
	case o.shots < 0:
		return fail("usage", "--shots is a number of screenshots, 0 or more").With("next", encode("frostline report --help"))
	case o.out == "":
		return fail("usage", "report needs a folder to write the bundle into").With("next", encode("frostline report --out /tmp"))
	}
	return nil
}

func (rc *reportCall) answer(ctx context.Context, args *schema.ReportArgs) (*object, *service.Failure) {
	run, saved, f := rc.runArg(ctx, deref(args.Run))
	if f != nil {
		return nil, f
	}
	if args.Redact != nil && rc.c.InputFile != nil {
		secrets, f := redactValues(rc.c.InputFile)
		if f != nil {
			return nil, f
		}
		rc.opts.secrets = secrets
	}
	rc.opts.secrets = append(rc.Logs.Secrets(), rc.opts.secrets...)
	stamp := rc.Clock.Now().UTC()
	bundle := report.New(rc.opts.secrets)
	got := rc.collect(ctx, run, saved, bundle, stamp)
	archive, err := bundle.Pack(run, stamp)
	if err == nil && float64(len(archive)) > rc.opts.maxMB*(1<<20) {
		err = fmt.Errorf("%w: bundle is %.1f MB (cap %.1f MB); reduce with --max-mb or fewer logs", report.ErrAudit, float64(len(archive))/(1<<20), rc.opts.maxMB)
	}
	if err != nil {
		return nil, fail("audit", strings.TrimPrefix(err.Error(), report.ErrAudit.Error()+": ")).With("path", encode(nil))
	}
	if err := rc.c.Commit(); err != nil {
		return nil, fail("permission", "report authorization changed")
	}
	name := fmt.Sprintf("frostline-report-%s-%s.tar.gz", run, stamp.Format("20060102T150405Z"))
	if err := rc.send(archive, name, stamp); err != nil {
		return nil, fail("device-failed", "the bundle could not be handed over: "+err.Error())
	}
	return rc.reply(run, name, archive, got, bundle.Files()), nil
}

// reply is the answer of a finished bundle, with the keys Python's gave in its order.
func (rc *reportCall) reply(run, name string, archive []byte, got collected, files int) *object {
	size := float64(len(archive)) / (1 << 20)
	where := path.Join(rc.opts.out, name)
	reply := newObject().set("ok", true).set("path", where).set("session", run).set("size_mb", py(math.Round(size*100)/100)).
		set("bytes", len(archive)).set("screenshots", got.shots).set("ips", got.ips).
		set("ui_tree", newObject().set("source", got.tree)).set("files", files).set("recipe_sha256", nullIfEmpty(got.recipe)).
		set("audit_files_with_values", 0)
	reply.set("summary", []string{
		"report  " + run,
		"  bundle   " + where,
		fmt.Sprintf("  size     %.1f MB · %d screenshot%s", size, got.shots, plural(got.shots)),
		fmt.Sprintf("  audit    0 secret values · %d crash report(s) · ui-tree %s", got.ips, got.tree),
		"  send     the .tar.gz yourself (report never uploads)",
	})
	return reply
}

func nullIfEmpty(s string) any {
	if s == "" {
		return nil
	}
	return s
}

func plural(n int) string {
	if n == 1 {
		return ""
	}
	return "s"
}

// reportHuman is the readable answer of report.
func reportHuman(reply *object) string {
	var o struct {
		Session string `json:"session"`
		Path    string `json:"path"`
		Tree    struct {
			Source string `json:"source"`
		} `json:"ui_tree"`
		SizeMB float64 `json:"size_mb"`
		Shots  int     `json:"screenshots"`
		IPS    int     `json:"ips"`
	}
	_ = json.Unmarshal(encode(reply), &o)
	return strings.Join([]string{
		"✓ Report  " + o.Session,
		"  Bundle  " + o.Path,
		fmt.Sprintf("  Size    %.1f MB · %d screenshot%s", o.SizeMB, o.Shots, plural(o.Shots)),
		fmt.Sprintf("  Audit   0 secret values · %d crash report(s) · ui-tree %s", o.IPS, o.Tree.Source),
		"  Send    the .tar.gz yourself (report never uploads)",
	}, "\n")
}

// redactValues reads the --redact file: a JSON object's values, or a JSON list's items.
func redactValues(file *os.File) ([][]byte, *service.Failure) {
	data, err := io.ReadAll(io.LimitReader(file, 1<<20))
	if err != nil {
		return nil, fail("usage", "cannot read the --redact file").With("next", encode("frostline report --help"))
	}
	var values [][]byte
	var object map[string]json.RawMessage
	var list []json.RawMessage
	switch {
	case json.Unmarshal(data, &object) == nil:
		for _, raw := range object {
			values = append(values, pyStr(raw))
		}
	case json.Unmarshal(data, &list) == nil:
		for _, raw := range list {
			values = append(values, pyStr(raw))
		}
	}
	return usableRedactions(slicesDeleteEmpty(values))
}

// Redactions a caller may add: a value of a few bytes (or one that is a part of the mark that replaces it) would match inside
// every mark and every word and grow a log without end; the list is bounded too, since each value is a pass over every file.
const (
	minRedactBytes = 6
	maxRedactions  = 1000
)

// usableRedactions refuses what the scrubber cannot take safely, rather than leave a value the caller asked to hide in the bundle.
func usableRedactions(in [][]byte) ([][]byte, *service.Failure) {
	if len(in) > maxRedactions {
		return nil, fail("usage", fmt.Sprintf("--redact holds %d values; the most is %d", len(in), maxRedactions)).With("next", encode("frostline report --help"))
	}
	for _, v := range in {
		if len(v) < minRedactBytes || isPartOfMark(v) {
			return nil, fail("usage", fmt.Sprintf("--redact values must be %d bytes or longer, and not part of %s", minRedactBytes, redact.Redacted)).With("next", encode("frostline report --help"))
		}
	}
	return in, nil
}

// pyStr is Python's str() of a JSON value, where a falsy one (null, false, 0, "", [], {}) adds no secret.
func pyStr(raw json.RawMessage) []byte {
	var text string
	if json.Unmarshal(raw, &text) == nil {
		return []byte(text)
	}
	switch s := strings.TrimSpace(string(raw)); s {
	case "null", "false", "0", "[]", "{}":
		return nil
	default:
		return []byte(s)
	}
}

func slicesDeleteEmpty(in [][]byte) [][]byte {
	out := in[:0]
	for _, v := range in {
		if len(v) > 0 {
			out = append(out, v)
		}
	}
	return out
}

// send hands the bundle to the caller as an out-dir artifact: a tar of the one file, in a file nobody else can open or change.
// The front takes a regular file (it checks its size against the descriptor), and the caller gets a read-only descriptor of a file
// whose name is already gone, so it can neither keep nor rewrite what the service wrote.
func (rc *reportCall) send(archive []byte, name string, at time.Time) error {
	if rc.c.Artifact == nil {
		return errors.New("this call has nowhere to put a file")
	}
	var framed bytes.Buffer
	tw := tar.NewWriter(&framed)
	header := &tar.Header{Name: name, Typeflag: tar.TypeReg, Mode: 0o644, Size: int64(len(archive)), ModTime: at}
	if err := tw.WriteHeader(header); err != nil {
		return fmt.Errorf("frame bundle: %w", err)
	}
	if _, err := tw.Write(archive); err != nil {
		return fmt.Errorf("frame bundle: %w", err)
	}
	if err := tw.Close(); err != nil {
		return fmt.Errorf("frame bundle: %w", err)
	}
	reader, err := rc.Report.Stage(framed.Bytes())
	if err != nil {
		return fmt.Errorf("stage bundle: %w", err)
	}
	defer func() { _ = reader.Close() }()
	if err = rc.c.Artifact(wire.Artifact{Name: "out", Kind: wire.ArtifactDir, Size: int64(framed.Len())}, reader); err != nil {
		return fmt.Errorf("publish bundle: %w", err)
	}
	return nil
}

// isPartOfMark says v is a part of the mark that replaces a redacted value.
func isPartOfMark(v []byte) bool { return bytes.Contains([]byte(redact.Redacted), v) }
