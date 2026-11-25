package mcp

import (
	"encoding/json"
	"math"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/cli/codemode"
)

const journalOracle = `
import json, sys
sys.path.insert(0, sys.argv[1])
import frostline_errors as ERR
spec = json.loads(sys.argv[2])
print(json.dumps(sorted(ERR.ERROR_CLASSES)))
for case in spec:
    entry = ERR.journal_entry(case["verb"], "mcp", case["mono"], case["utc"], case["wall"], json.loads(case["record"]),
                              result_bytes=case["bytes"], images=case["images"], device=case["device"],
                              env={"FROSTLINE_EVAL_RUN": case["run"]} if case["run"] is not None else {})
    print(ERR.json_dumps(entry))
`

// TestJournalLineMatchesPython compares the journal line with frostline_errors.journal_entry byte for byte, and the
// error class list with ERROR_CLASSES.
func TestJournalLineMatchesPython(t *testing.T) {
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("Python supplied by the CLI check environment")
	}
	device, empty := "sim-1", ""
	type jcase struct {
		Verb   any                `json:"verb"`
		Device *string            `json:"device"`
		Run    *string            `json:"run"`
		Record string             `json:"record"`
		images []*codemode.Record `json:"-"`
		Mono   float64            `json:"mono"`
		UTC    float64            `json:"utc"`
		Wall   float64            `json:"wall"`
		Bytes  int                `json:"bytes"`
		Images int                `json:"images"`
	}
	run := "eval-7"
	image, err := codemode.ParseRecord([]byte(`{"type":"image","data":"QUJD","mimeType":"image/png"}`))
	if err != nil {
		t.Fatal(err)
	}
	cases := []jcase{
		{Verb: "execute", Record: `{"ok": true, "ms": 12.5, "next": "d.look()", "session": "s1"}`, Mono: 1234.56789, UTC: 1795600000.4567, Wall: 812.34, Device: &device, Run: &run},
		{Verb: "search", Record: `{"ok": false, "error": "usage", "message": "x", "app_ms": 3}`, Mono: 1.0001, UTC: 1795600001.25, Wall: 0.05, Device: &empty},
		{Verb: "unknown", Record: `{"ok": false, "error": "made-up", "next": {"a": 1}, "session": 5}`, Mono: 2.0004, UTC: 1795600002.999, Wall: 1.25},
		{Verb: "unknown", Record: `{"ok": false, "error": "unknown tool x"}`, Mono: 3.5, UTC: 1795600003.5, Wall: 2.0625, images: []*codemode.Record{image}},
	}
	for i := range cases {
		record, parseErr := codemode.ParseRecord([]byte(cases[i].Record))
		if parseErr != nil {
			t.Fatal(parseErr)
		}
		result := resultOf(record, cases[i].images, false)
		cases[i].Bytes = len(result.text) + 4*len(cases[i].images)
		cases[i].Images = len(cases[i].images)
	}
	spec, _ := json.Marshal(cases)
	tools, _ := filepath.Abs("../../../stack/tools")
	out, err := exec.CommandContext(t.Context(), "python3", "-B", "-c", journalOracle, tools, string(spec)).Output() // #nosec G204 -- test oracle
	if err != nil {
		t.Fatal(err)
	}
	lines := strings.Split(strings.TrimSpace(string(out)), "\n")
	var classes []string
	if err := json.Unmarshal([]byte(lines[0]), &classes); err != nil {
		t.Fatal(err)
	}
	mine := slices.Clone(errorClasses)
	slices.Sort(mine)
	if !slices.Equal(mine, classes) {
		t.Fatalf("errorClasses differ from frostline_errors.ERROR_CLASSES:\n go: %v\n py: %v", mine, classes)
	}
	for i, c := range cases {
		record, parseErr := codemode.ParseRecord([]byte(c.Record))
		if parseErr != nil {
			t.Fatal(parseErr)
		}
		result := resultOf(record, c.images, false)
		journal := &Journal{}
		if c.Run != nil {
			journal.Run = *c.Run
		}
		seconds := math.Floor(c.UTC)
		started := time.Unix(int64(seconds), int64(math.Round((c.UTC-seconds)*1e6))*1000)
		if got := journal.line(c.Verb, c.Mono, started, c.Wall, result, c.Device); got != lines[i+1] {
			t.Errorf("case %d:\n go: %s\n py: %s", i, got, lines[i+1])
		}
	}
}
