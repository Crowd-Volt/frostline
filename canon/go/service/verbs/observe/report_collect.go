package observeverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"path"
	"slices"
	"strconv"
	"strings"
	"time"

	"frostline/domain/model"
	"frostline/domain/report"
	"frostline/ports"
)

// What a bundle takes of a run's own folder, by name: the call record and the supervisor's and the launcher's logs.
func runFiles() []string {
	return []string{"agent-calls.jsonl", "supervisor.log", "run-sh.log", "stallsnap.log", "sample.jsonl", "boot.json",
		"readahead-record.json", "order-check.json", "relaunches.jsonl", "held-keys.json"}
}

// storedRecords are the run's records the store keeps, by the name the bundle gives them: only the bundle's entry names, the run's
// folder has no such files.
func storedRecords(name string) (ports.RunDocKind, bool) {
	switch name {
	case "held-keys.json":
		return ports.RunHeldKeys, true
	case "boot.json":
		return ports.RunBoot, true
	}
	return "", false
}

// runRecord is the run's record of that name, scrubbed-ready text: the keys it holds and its boot record come from the store, the
// rest from the folder.
func (f runFolder) runRecord(name string) (string, bool) {
	kind, stored := storedRecords(name)
	if !stored {
		return f.tail(f.path(), name)
	}
	doc, found, err := f.rc.Logs.RunDoc(f.ctx, path.Base(f.dir), kind)
	if err != nil || !found {
		return "", false
	}
	return report.Tail(doc, report.LogTailLines, report.LogMaxBytes), true
}

// Bounds of what one bundle reads: folders listed besides the run's own, files of a folder looked at, bytes of a picture or a report.
const (
	subfolders   = 32
	folderFiles  = 256
	shotBytes    = 4 << 20
	jsonBytes    = 8 << 20
	treeFilesMax = 64
)

// collected is what a bundle reports of what it took.
type collected struct {
	tree   string
	recipe string
	shots  int
	ips    int
}

type runFolder struct {
	rc  *reportCall
	ctx context.Context
	dir string
}

func (f runFolder) path(parts ...string) model.GuestPath {
	return model.NewGuestPath(path.Join(append([]string{f.dir}, parts...)...))
}

// regular lists the plain files of a folder (nil when it is not there), by name.
func (f runFolder) regular(parts ...string) []string {
	entries, err := f.rc.Logs.Entries(f.ctx, f.path(parts...))
	if err != nil {
		return nil
	}
	var names []string
	for _, e := range entries {
		if e.Regular {
			names = append(names, e.Name)
		}
	}
	slices.Sort(names)
	if len(names) > folderFiles {
		names = names[:folderFiles]
	}
	return names
}

// folders lists the folders of a folder (anything that is not a plain file, the listing cannot say more), by name.
func (f runFolder) folders() []string {
	entries, err := f.rc.Logs.Entries(f.ctx, f.path())
	if err != nil {
		return nil
	}
	var names []string
	for _, e := range entries {
		if !e.Regular && !strings.HasPrefix(e.Name, ".") {
			names = append(names, e.Name)
		}
	}
	slices.Sort(names)
	if len(names) > subfolders {
		names = names[:subfolders]
	}
	return names
}

// read reads up to limit bytes of a file; with tail, the last limit bytes of a bigger one. ok is false for a file that is not there.
func (f runFolder) read(dir model.GuestPath, name string, limit int64, tail bool) (data []byte, ok bool) {
	file, err := f.rc.Logs.Open(f.ctx, dir, name)
	if err != nil {
		return nil, false
	}
	defer func() { _ = file.Close() }()
	size := file.Size()
	start := int64(0)
	if size > limit {
		if !tail {
			return nil, false
		}
		start = size - limit
	}
	data = make([]byte, size-start)
	n, err := file.ReadAt(data, start)
	if err != nil && n != len(data) {
		return nil, false
	}
	return data, true
}

func (f runFolder) tail(dir model.GuestPath, name string) (string, bool) {
	data, ok := f.read(dir, name, report.LogMaxBytes, true)
	if !ok {
		return "", false
	}
	return report.Tail(data, report.LogTailLines, report.LogMaxBytes), true
}

// collect puts into the bundle what the run left, in the layout Python's bundle had. Every part is optional: a run that never got
// far has few of them.
func (rc *reportCall) collect(ctx context.Context, run string, saved *record, b *report.Bundle, now time.Time) collected {
	dir := path.Join(rc.runsDir(), run)
	f := runFolder{rc: rc, ctx: ctx, dir: dir}
	var got collected
	facts := rc.Report.Facts(ctx)
	got.recipe = facts.RecipeSHA
	doc, _ := json.MarshalIndent(struct {
		Generated string          `json:"generated_utc"`
		Run       string          `json:"run"`
		Session   string          `json:"session"`
		Kit       json.RawMessage `json:"kit"`
		Host      json.RawMessage `json:"host"`
		Setup     json.RawMessage `json:"setup_status"`
	}{now.Format("20060102T150405Z"), dir, run, orNull(facts.Kit), orNull(facts.Host), orNull(facts.Setup)}, "", " ")
	b.Text("report.json", doc)
	rc.session(ctx, run, b)

	// the run's own records and logs, scrubbed excerpts
	for _, name := range runFiles() {
		text, ok := f.runRecord(name)
		if !ok {
			continue
		}
		if name == "agent-calls.jsonl" {
			text = report.CallsForReport(string(scrubbed(b, []byte(text))))
		}
		b.Text("run/"+name, []byte(text))
	}
	for _, name := range f.regular("run") {
		if text, ok := f.tail(f.path("run"), name); ok {
			b.Text("run/"+name, []byte(text))
		}
	}
	for _, name := range f.regular("doctor") {
		if text, ok := f.tail(f.path("doctor"), name); ok {
			b.Text("doctor/"+name, []byte(text))
		}
	}
	if saved != nil {
		for _, log := range [...]struct{ from, to string }{{"stderr.log", "app-stderr.txt"}, {"stdout.log", "app-stdout.txt"}} {
			if saved.AppRun.IsZero() {
				break
			}
			if text, ok := f.tail(saved.AppRun, log.from); ok {
				b.Text("logs/"+log.to, []byte(text))
			}
		}
		if live := saved.State != "ended" && saved.State != "failed"; live && !saved.Frames.IsZero() {
			if text, ok := f.tail(saved.Frames, "frostline-js-console.log"); ok {
				b.Text("logs/js-console.txt", []byte(text))
			}
		}
	}
	got.shots = f.shots(b, rc.opts.shots)
	calls, _ := f.read(f.path(), "agent-calls.jsonl", report.LogMaxBytes, true)
	transcript := report.Tail(calls, report.LogTailLines, report.LogMaxBytes)
	got.tree = f.uiTree(b, transcript)
	f.flow(b, transcript)
	got.ips = f.crash(b, run)
	return got
}

func orNull(raw []byte) json.RawMessage {
	if len(raw) == 0 {
		return json.RawMessage("null")
	}
	return raw
}

// scrubbed is the scrubbed form of text, for a step that rewrites rows of a file the scrubber has to see whole first.
func scrubbed(b *report.Bundle, text []byte) []byte { return b.Scrubbed(text) }

// session adds the stored record of the run's session, when the store still has one.
func (rc *reportCall) session(ctx context.Context, run string, b *report.Bundle) {
	_, records, f := rc.storedSessions(ctx, run)
	if f != nil {
		return
	}
	actual := path.Join(rc.runsDir(), run)
	keys := make([]string, 0, len(records))
	for key := range records {
		keys = append(keys, key)
	}
	slices.Sort(keys)
	rec := storedRecordOf(actual, keys, records)
	if rec == nil {
		return
	}
	var pretty bytes.Buffer
	if json.Indent(&pretty, rec.raw, "", " ") != nil {
		return
	}
	b.Text("session.json", pretty.Bytes())
}

// shots adds the newest screenshots of the run, as many as asked and as the bundle's picture budget allows.
func (f runFolder) shots(b *report.Bundle, wanted int) int {
	names := f.regular("shots")
	var pngs []string
	for _, name := range names {
		if strings.HasSuffix(strings.ToLower(name), ".png") {
			pngs = append(pngs, name)
		}
	}
	slices.Reverse(pngs) // the names carry their time: the last is the newest
	budget, n := report.ShotsBytes, 0
	for _, name := range pngs {
		if n >= wanted || budget <= 0 {
			break
		}
		data, ok := f.read(f.path("shots"), name, shotBytes, false)
		if !ok {
			continue
		}
		b.Raw(fmt.Sprintf("shots/%02d-%s", n, name), data)
		budget -= len(data)
		n++
	}
	return n
}

// uiTree adds the tree at failure: a tree the run saved, else the last tree its call record carried. It says which.
func (f runFolder) uiTree(b *report.Bundle, transcript string) string {
	var saved []runFile
	for _, name := range f.regular() {
		saved = append(saved, runFile{"", name})
	}
	for _, sub := range f.folders() {
		for _, name := range f.regular(sub) {
			saved = append(saved, runFile{sub, name})
		}
		if len(saved) > treeFilesMax*8 {
			break
		}
	}
	var trees []runFile
	for _, file := range saved {
		if strings.HasSuffix(strings.ToLower(file.name), ".json") && strings.Contains(strings.ToLower(file.name), "tree") {
			trees = append(trees, file)
		}
	}
	if len(trees) > 0 {
		newest := trees[len(trees)-1]
		if data, ok := f.read(f.path(newest.dir), newest.name, jsonBytes, false); ok {
			b.Text("ui-tree.json", report.RedactSecureTree(data))
			return newest.name
		}
	}
	var last json.RawMessage
	for _, line := range report.Lines(transcript) {
		row, ok := report.ParseRow(line)
		if !ok {
			continue
		}
		if verb := row.Verb(); verb == "look" || verb == "ui-tree" || verb == "find" { // `look --raw`; the others name older rows
			if result, has := row.Result(); has && result.Has("nodes") {
				last = result.Raw()
			}
		}
	}
	if last != nil {
		b.Text("ui-tree.json", report.RedactSecureTree(last))
		return "transcript"
	}
	return "unavailable"
}

type runFile struct{ dir, name string }

// flow adds the flow files of the run and the steps of its call record that ran one.
func (f runFolder) flow(b *report.Bundle, transcript string) {
	for _, name := range f.regular() {
		if strings.HasSuffix(strings.ToLower(name), ".json") && strings.Contains(strings.ToLower(name), "flow") {
			if data, ok := f.read(f.path(), name, jsonBytes, false); ok {
				b.Text("flow/"+name, data)
			}
		}
	}
	var keep []string
	for _, line := range report.Lines(transcript) {
		row, ok := report.ParseRow(line)
		if ok && strings.Contains(row.ResultCommand(), "flow") {
			keep = append(keep, line)
		}
	}
	if len(keep) > 0 {
		b.Text("flow/steps.jsonl", []byte(report.CallsForReport(strings.Join(keep, "\n"))))
	}
}

// crash adds the crash reports the run folder holds and the autopsy of the run: the analysis `frostline autopsy` gives of it, as
// the same engine reads the same folder.
func (f runFolder) crash(b *report.Bundle, run string) int {
	n := 0
	scan := func(sub string) {
		for _, name := range f.regular(sub) {
			if n >= report.IPSMax {
				return
			}
			if !strings.HasSuffix(strings.ToLower(name), ".ips") {
				continue
			}
			if data, ok := f.read(f.path(sub), name, report.IPSBytes, false); ok {
				b.Text("crash/"+strconv.Itoa(n)+"-"+name, data)
				n++
			}
		}
	}
	scan("")
	for _, sub := range f.folders() {
		scan(sub)
	}
	if doc := f.rc.autopsyDocument(f.ctx, run); doc != nil {
		b.Text("crash/autopsy.json", doc)
	}
	return n
}

// autopsyDocument is the autopsy of the run, indented as the bundle's other documents are; nil when the box has no engine or the
// engine could not read the run (a bundle of what the run left is worth having without it).
func (rc *reportCall) autopsyDocument(ctx context.Context, run string) []byte {
	if rc.Autopsy == nil {
		return nil
	}
	req, f := rc.autopsyRequest(ctx, run, rc.unnamed)
	if f != nil {
		return nil
	}
	req.Secrets = rc.opts.secrets
	answer, f := rc.ask(ctx, rc.Autopsy, req)
	if f != nil {
		return nil
	}
	var pretty bytes.Buffer
	if json.Indent(&pretty, answer.Result, "", " ") != nil {
		return nil
	}
	return pretty.Bytes()
}
