package calllog_test

import (
	"context"
	"strings"
	"testing"
	"time"

	"frostline/domain/model"
	"frostline/service/calllog"
)

type runs struct {
	device model.DeviceID
	lines  []string
	scale  model.TimeScale
}

func (r *runs) RecordCall(_ context.Context, device model.DeviceID, line func(model.TimeScale) []byte, _ func() bool) error {
	r.device = device
	if built := line(r.scale); built != nil {
		r.lines = append(r.lines, string(built))
	}
	return nil
}

// A row is the line Python's transcript writes: t, argv and result, with the reply's keys in order.
func TestARowIsOnePythonShapedLine(t *testing.T) {
	t.Parallel()
	began := time.Unix(1_790_000_000, 123_456_789)
	for _, tc := range []struct {
		name, result, want string
		argv               []string
		scale              model.TimeScale
	}{
		{name: "ms added", argv: []string{"look"}, result: `{"ok":true,"cmd":"look","u":"<&>"}`,
			want: `{"t":1790000000.123,"argv":["look"],"result":{"ok":true,"cmd":"look","u":"<&>","ms":12.5}}`},
		{name: "own ms kept, app time on a scaled device", argv: []string{"look"}, scale: 4, result: `{"ms":40.0}`,
			want: `{"t":1790000000.123,"argv":["look"],"result":{"ms":40.0,"app_ms":10.0,"time_scale":4}}`},
		{name: "private members left out", argv: []string{"look", "--broker-frame"}, result: `{"_presented":"raw","ok":true,"ms":1}`,
			want: `{"t":1790000000.123,"argv":["look","--broker-frame"],"result":{"ok":true,"ms":1}}`},
		{name: "a 3x picture is left out, a small one kept", argv: []string{"look"}, result: `{"png_b64":"` + strings.Repeat("A", 1<<20) + `","image_b64":"QUJD","ms":1}`,
			want: `{"t":1790000000.123,"argv":["look"],"result":{"image_b64":"QUJD","ms":1}}`},
		{name: "a flow's command line", argv: []string{"test", "flow", "--env", "TOKEN=x"}, result: `{"ms":1}`,
			want: `{"t":1790000000.123,"argv":["test","flow"],"result":{"ms":1}}`},
		{name: "a URL", argv: []string{"device", "open-url", "app://login?token=x"}, result: `{"ms":1}`,
			want: `{"t":1790000000.123,"argv":["device","open-url"],"result":{"ms":1}}`},
		{name: "a push's payload", argv: []string{"device", "push", "org.example.toy", "--payload-text", `{"aps":{"alert":"code 123456"}}`},
			result: `{"ok":true,"delivered":true,"outcome":"offered","ms":1}`,
			want:   `{"t":1790000000.123,"argv":["device","push"],"result":{"ok":true,"delivered":true,"outcome":"offered","ms":1}}`},
		{name: "the text put on the clipboard", argv: []string{"device", "clipboard", "--set=123456"}, result: `{"ok":true,"set":true,"bytes":6,"ms":1}`,
			want: `{"t":1790000000.123,"argv":["device","clipboard"],"result":{"ok":true,"set":true,"bytes":6,"ms":1}}`},
		{name: "the text read from the clipboard", argv: []string{"device", "clipboard"}, result: `{"ok":true,"text":"otp 123456","change_count":3,"ms":1}`,
			want: `{"t":1790000000.123,"argv":["device","clipboard"],"result":{"ok":true,"change_count":3,"ms":1}}`},
		{name: "a fake answer", argv: []string{"net", "fake", "--fake-json={\"body\":\"card 123456\"}"}, result: `{"ok":true,"id":1,"for":"/cart?user=123456","gives":"status 200","ms":1}`,
			want: `{"t":1790000000.123,"argv":["net","fake"],"result":{"ok":true,"id":1,"ms":1}}`},
		{name: "the app's calls", argv: []string{"net", "calls", "--show=card"}, result: `{"ok":true,"calls":[{"url":"https://a.test/123456"}],"total":1,"unmet":["no call met 123456"],"ms":1}`,
			want: `{"t":1790000000.123,"argv":["net","calls"],"result":{"ok":true,"total":1,"ms":1}}`},
		{name: "a probe is kept as it was", argv: []string{"net", "probe", "https://a.test/health"}, result: `{"ok":true,"ms":1}`,
			want: `{"t":1790000000.123,"argv":["net","probe","https://a.test/health"],"result":{"ok":true,"ms":1}}`},
		{name: "status is not kept", argv: []string{"status"}, result: `{"ok":true}`},
		{name: "the core's own verbs are not kept", argv: []string{"_blob", "need"}, result: `{"ok":true}`},
		{name: "not an object", argv: []string{"look"}, result: `[1]`},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			kept := &runs{scale: tc.scale}
			err := calllog.New(kept).Record(t.Context(), &calllog.Row{Device: "d1", Argv: tc.argv, Result: []byte(tc.result),
				Began: began, Took: 12_500 * time.Microsecond})
			if err != nil {
				t.Fatal(err)
			}
			got := ""
			if len(kept.lines) == 1 {
				got = kept.lines[0]
			}
			if got != tc.want || len(kept.lines) > 1 || tc.want != "" && kept.device != "d1" {
				t.Fatalf("lines %q on %q, want %q", kept.lines, kept.device, tc.want)
			}
		})
	}
}

// A secret put on the command line is refused; the log keeps the options and a ref, never the word.
func TestATypedSecretOnTheLineIsNotKept(t *testing.T) {
	runs := &keptRuns{}
	row := calllog.Row{Argv: []string{"type", "--secret", "--into=Password", "hunter2", "@e3~s1"}, Result: []byte(`{"cmd":"type","ok":false}`)}
	if err := calllog.New(runs).Record(t.Context(), &row); err != nil {
		t.Fatal(err)
	}
	if strings.Contains(runs.line, "hunter2") || !strings.Contains(runs.line, `["type","--secret","--into=Password","@e3~s1"]`) {
		t.Fatalf("line %s", runs.line)
	}
}

// Every word after -- is a text, whatever it looks like.
func TestAWordAfterTheDoubleDashIsNotKept(t *testing.T) {
	runs := &keptRuns{}
	row := calllog.Row{Argv: []string{"type", "--secret", "--into=Password", "--", "--hunter2", "-x", "@e3~s1"},
		Result: []byte(`{"cmd":"type","ok":false}`)}
	if err := calllog.New(runs).Record(t.Context(), &row); err != nil {
		t.Fatal(err)
	}
	if strings.Contains(runs.line, "hunter2") || strings.Contains(runs.line, `"-x"`) ||
		!strings.Contains(runs.line, `["type","--secret","--into=Password","--","@e3~s1"]`) {
		t.Fatalf("line %s", runs.line)
	}
}

type keptRuns struct {
	line  string
	norun bool // the device's session has no run: no row is kept and the pin is never asked
}

func (r *keptRuns) RecordCall(_ context.Context, _ model.DeviceID, line func(model.TimeScale) []byte, pin func() bool) error {
	if r.norun {
		return nil
	}
	built := string(line(1))
	if pin != nil && !pin() {
		return nil
	}
	r.line = built
	return nil
}
