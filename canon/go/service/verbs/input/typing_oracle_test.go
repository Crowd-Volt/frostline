package inputverbs_test

import (
	"bytes"
	"context"
	"encoding/json"
	"math/rand/v2"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/domain/typing"
)

type row struct {
	Text  string `json:"text"`
	Hash  string `json:"hash,omitempty"`
	PID   int    `json:"pid,omitempty"`
	Index int    `json:"index"`
	Web   bool   `json:"web,omitempty"`
}

type judgeCase struct {
	Text    string `json:"text"`
	Key     string `json:"key"`
	Earlier string `json:"earlier"`
	Value   string `json:"value"`
	Before  []row  `json:"before"`
	After   []row  `json:"after"`
	Seen    bool   `json:"seen"`
	Secret  bool   `json:"secret"`
}

type fieldName struct {
	PID   int `json:"pid"`
	Index int `json:"index"`
}

type judgeAnswer struct { //nolint:govet // the Python object
	Field     *fieldName `json:"field"`
	State     string     `json:"state"`
	Count     int        `json:"count"`
	How       string     `json:"how"`
	Own       *int       `json:"own"`
	Loss      bool       `json:"loss"`
	Inserted  bool       `json:"inserted"`
	Formatted bool       `json:"formatted"`
	Split     []int      `json:"split"`
	Compare   string     `json:"compare"`
	Mismatch  string     `json:"mismatch"`
}

type fieldEvent struct {
	Mode     string `json:"mode"`
	Delay    int64  `json:"delay"`
	Reformat int64  `json:"reformat"`
}

type pacedCase struct {
	Earlier        string       `json:"earlier"`
	Text           string       `json:"text"`
	Events         []fieldEvent `json:"events"`
	ReadMS         int64        `json:"read_ms"`
	UnreadableFrom int          `json:"unreadable_from"`
	Caret          bool         `json:"caret"`
	Starved        bool         `json:"starved"`
}

type pacedAnswer struct { //nolint:govet // the Python object
	OK          bool     `json:"ok"`
	Reason      string   `json:"reason"`
	Value       *string  `json:"value"`
	Typed       int      `json:"typed"`
	Repairs     int      `json:"repairs"`
	Log         []string `json:"log"`
	FirstWaited bool     `json:"first_waited"`
	Left        bool     `json:"left"`
}

type queuedEvent struct {
	mode, kind string
	char       rune
	at         int64
	order      int
}

// fakeField is the oracle's Fake: a controlled text input in virtual milliseconds.
type fakeField struct {
	c            *pacedCase
	value        string
	queue        []queuedEvent
	log          []string
	t            int64
	sends, reads int
}

func (f *fakeField) Now() time.Time {
	return time.Unix(1_000_000, 0).Add(time.Duration(f.t) * time.Millisecond)
}

func (f *fakeField) Sleep(_ context.Context, d time.Duration) { f.t += d.Milliseconds() }

func (f *fakeField) push(kind string, char rune) {
	e := f.c.Events[f.sends%len(f.c.Events)]
	f.sends++
	f.queue = append(f.queue, queuedEvent{at: f.t + e.Delay, order: f.sends, mode: e.Mode, kind: kind, char: char})
	if e.Reformat != 0 {
		f.queue = append(f.queue, queuedEvent{at: f.t + e.Delay + e.Reformat, order: f.sends, mode: "format"})
	}
}

func (f *fakeField) Key(_ context.Context, index int) error {
	f.log = append(f.log, "key "+strconv.Itoa(index))
	f.push("key", []rune(f.c.Text)[index])
	return nil
}

func (f *fakeField) Backspace(context.Context) error {
	f.log = append(f.log, "backspace")
	f.push("backspace", 0)
	return nil
}

func (f *fakeField) CaretEnd(context.Context) bool {
	f.log = append(f.log, "caret")
	return f.c.Caret
}

func (f *fakeField) Starved() bool { return f.c.Starved }

func (f *fakeField) Read(context.Context) (string, bool) {
	f.reads++
	f.t += f.c.ReadMS
	var due, left []queuedEvent
	for _, q := range f.queue {
		if q.at <= f.t {
			due = append(due, q)
		} else {
			left = append(left, q)
		}
	}
	f.queue = left
	// Python sorts the tuples (at, order, mode, kind, char).
	slices.SortFunc(due, func(a, b queuedEvent) int {
		if a.at != b.at {
			return int(a.at - b.at)
		}
		if a.order != b.order {
			return a.order - b.order
		}
		return strings.Compare(a.mode, b.mode)
	})
	for _, q := range due {
		switch {
		case q.mode == "format":
			digits := []rune(strings.Map(func(r rune) rune {
				if r >= '0' && r <= '9' || r >= 'a' && r <= 'z' {
					return r
				}
				return -1
			}, f.value))
			if len(digits) != 0 {
				f.value = "(" + string(digits[:min(3, len(digits))]) + ")"
				if len(digits) > 3 {
					f.value += " " + string(digits[3:])
				}
			}
		case q.mode == "lost":
		case q.kind == "backspace":
			if r := []rune(f.value); len(r) != 0 {
				f.value = string(r[:len(r)-1])
			}
		case q.mode == "double":
			f.value += string(q.char) + string(q.char)
		case q.mode == "mid":
			f.value = string(q.char) + f.value
		default:
			f.value += string(q.char)
		}
	}
	if f.c.UnreadableFrom != 0 && f.reads >= f.c.UnreadableFrom {
		return "", false
	}
	return f.value, true
}

// pick returns one of the words.
func pick[T any](r *rand.Rand, words ...T) T {
	var none T
	if len(words) == 0 {
		return none
	}
	return words[r.IntN(len(words))]
}

// word is a short text over letters that collide often, with the characters the judge treats specially.
func oracleWord(r *rand.Rand, most int) string {
	alphabets := []string{"ab", "abx", "0123456789", "ab () -.", "abéû\U0001F680", "AaBbß", "--–'’",
		"•", "20(2) 5-"}
	letters := []rune(pick(r, alphabets...))
	out := make([]rune, r.IntN(most+1))
	for i := range out {
		out[i] = letters[r.IntN(len(letters))]
	}
	return string(out)
}

// mutate is what a field can show after text went into earlier.
func mutate(r *rand.Rand, earlier, text string) string {
	e, t := []rune(earlier), []rune(text)
	at := r.IntN(len(e) + 1)
	whole := string(e[:at]) + text + string(e[at:])
	switch r.IntN(9) {
	case 0:
		return earlier + text
	case 1:
		return whole
	case 2: // over a selection
		return string(e[:at]) + text + string(e[at+r.IntN(len(e)-at+1):])
	case 3: // lost keys
		kept := slices.DeleteFunc(slices.Clone(t), func(rune) bool { return r.IntN(4) == 0 })
		return string(e[:at]) + string(kept) + string(e[at:])
	case 4: // doubled keys
		var doubled []rune
		for _, c := range t {
			doubled = append(doubled, c)
			if r.IntN(3) == 0 {
				doubled = append(doubled, c)
			}
		}
		return earlier + string(doubled)
	case 5:
		return strings.Repeat("•", max(0, len(e)+len(t)+r.IntN(5)-2))
	case 6: // a phone mask
		digits := []rune(earlier + text)
		if len(digits) >= 7 {
			return "(" + string(digits[:3]) + ") " + string(digits[3:6]) + "-" + string(digits[6:])
		}
		return string(digits)
	case 7:
		return oracleWord(r, 8)
	}
	return text
}

func judgeCases(r *rand.Rand, n int) []judgeCase {
	out := make([]judgeCase, n)
	for i := range out {
		text := oracleWord(r, 6)
		if r.IntN(8) == 0 {
			text = pick(r, "2025550101", "5550101", "a--b", "mississippi")
		}
		earlier := pick(r, "", "", oracleWord(r, 5), "•••")
		c := judgeCase{Text: text, Earlier: earlier, Value: mutate(r, earlier, text), Seen: r.IntN(5) != 0, Secret: r.IntN(3) == 0}
		if r.IntN(2) == 0 {
			c.Key = "00112233445566778899aabbccddeeff"
		}
		for index := range r.IntN(4) {
			b := pick(r, "", oracleWord(r, 4), "••", earlier)
			f := row{Index: index, Text: b, Web: r.IntN(5) == 0}
			if r.IntN(6) == 0 {
				f.PID = 40
			}
			if r.IntN(4) != 0 {
				c.Before = append(c.Before, f)
			}
			if r.IntN(2) == 0 {
				f.Text = mutate(r, b, text)
			}
			if typing.IsSecure(f.Text) && r.IntN(2) == 0 {
				f.Hash = typing.ValueHash(c.Key, pick(r, text, "other"))
			}
			if r.IntN(8) != 0 {
				c.After = append(c.After, f)
			}
		}
		out[i] = c
	}
	return out
}

func pacedCases(r *rand.Rand, n int) []pacedCase {
	out := make([]pacedCase, n)
	for i := range out {
		c := pacedCase{Text: pick(r, "a", "hello", "2025550101", "abcabc", "user99"), Earlier: pick(r, "", "", "x", "12"),
			ReadMS: pick(r, int64(3), 11, 47, 311), Caret: r.IntN(3) != 0, Starved: r.IntN(5) == 0}
		if r.IntN(12) == 0 {
			c.UnreadableFrom = 1 + r.IntN(30)
		}
		reformats := r.IntN(3) == 0
		for range 3 + r.IntN(9) {
			e := fieldEvent{Mode: "ok", Delay: pick(r, int64(1), 19, 83, 233, 701, 1201, 2603, 6007)}
			if r.IntN(3) != 0 {
				e.Delay = pick(r, int64(1), 19, 83)
			}
			switch r.IntN(14) {
			case 0, 1:
				e.Mode = "lost"
			case 2:
				e.Mode = "double"
			case 3:
				e.Mode = "mid"
			}
			if reformats && r.IntN(2) == 0 {
				e.Reformat = pick(r, int64(23), 131, 457, 1303)
			}
			c.Events = append(c.Events, e)
		}
		out[i] = c
	}
	return out
}

func oracleValues(rows []row) *typing.Values {
	out := typing.NewValues()
	for _, f := range rows {
		out.Set(typing.Field{Hosted: f.PID != 0, PID: f.PID, Index: f.Index}, typing.Value{Text: f.Text, Hash: f.Hash, Web: f.Web})
	}
	return out
}

func judged(c *judgeCase) judgeAnswer {
	before, after := oracleValues(c.Before), oracleValues(c.After)
	verdict := typing.Judge(before, after, c.Text, c.Key)
	var got judgeAnswer
	if verdict.State != typing.NoField {
		got.Field = &fieldName{PID: verdict.Field.PID, Index: verdict.Field.Index}
		got.State, got.How, got.Count = verdict.State.String(), verdict.How, verdict.Count
		if verdict.State == typing.Arrived {
			got.Count = 0
		}
	}
	if n, ok := typing.OwnChars(c.Earlier, c.Seen, c.Value); ok {
		got.Own = &n
	}
	got.Loss = typing.KeyLoss(c.Earlier, c.Value, c.Text)
	got.Inserted = typing.Inserted(c.Earlier, c.Value, c.Text)
	got.Formatted = typing.FormattedMatch(c.Earlier, c.Value, c.Text)
	if shown, ok := typing.Split(c.Earlier, c.Value, c.Text); ok {
		got.Split = []int{shown.Typed, shown.Extra}
	}
	got.Compare = typing.CompareKind(c.Earlier, c.Value, c.Text)
	got.Mismatch = typing.Mismatch(c.Earlier, &c.Value, c.Text, c.Secret, 1)
	return got
}

// The typed-field check is Python's, still run by a flow's inputText: random reads and a simulated lossy, reformatting field go
// through both, and every verdict, and every key, backspace and caret move of a paced fill, must agree.
func TestTheTypedFieldCheckAgreesWithPython(t *testing.T) {
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3")
	}
	r := rand.New(rand.NewPCG(1747, 16)) //nolint:gosec // seeded so that a failure replays
	input := struct {
		Judge []judgeCase `json:"judge"`
		Paced []pacedCase `json:"paced"`
	}{judgeCases(r, 20000), pacedCases(r, 1500)}
	raw, err := json.Marshal(input)
	if err != nil {
		t.Fatal(err)
	}
	cmd := exec.CommandContext(t.Context(), "python3", "-I", filepath.Join("testdata", "typing_oracle.py"), //nolint:gosec // the kit's own oracle
		filepath.Join("..", "..", "..", "..", "stack", "tools"))
	cmd.Stdin = bytes.NewReader(raw)
	cmd.Env = append(os.Environ(), "TMPDIR="+t.TempDir())
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	answered, err := cmd.Output()
	if err != nil {
		t.Fatalf("oracle: %v\n%s", err, stderr.String())
	}
	var want struct {
		Judge []judgeAnswer `json:"judge"`
		Paced []pacedAnswer `json:"paced"`
	}
	if err := json.Unmarshal(answered, &want); err != nil || len(want.Judge) != len(input.Judge) || len(want.Paced) != len(input.Paced) {
		t.Fatalf("oracle output: %v", err)
	}
	counts, wrong := map[string]int{}, 0
	for i := range input.Judge {
		got := judged(&input.Judge[i])
		counts["state "+got.State+" "+got.How]++
		if got.Loss {
			counts["loss"]++
		}
		if got.Formatted {
			counts["formatted"]++
		}
		if !reflect.DeepEqual(got, want.Judge[i]) {
			wrong++
			if wrong <= 5 {
				data, _ := json.Marshal(input.Judge[i])
				mine, _ := json.Marshal(got)
				theirs, _ := json.Marshal(want.Judge[i])
				t.Errorf("judge %d: %s\n    go %s\npython %s", i, data, mine, theirs)
			}
		}
	}
	for i := range input.Paced {
		c := &input.Paced[i]
		field := &fakeField{c: c, value: c.Earlier, log: []string{}}
		result, err := typing.RunAck(t.Context(), field, c.Earlier, c.Text)
		if err != nil {
			t.Fatal(err)
		}
		got := pacedAnswer{OK: result.OK, Reason: result.Reason, Value: result.Value, Typed: result.Typed, Repairs: result.Repairs,
			Log: field.log, FirstWaited: result.FirstWaited, Left: result.LeftFocus}
		counts["paced "+got.Reason]++
		if got.Left {
			counts["paced left"]++
		}
		if !reflect.DeepEqual(got, want.Paced[i]) {
			wrong++
			if wrong <= 8 {
				data, _ := json.Marshal(c)
				mine, _ := json.Marshal(got)
				theirs, _ := json.Marshal(want.Paced[i])
				t.Errorf("paced %d: %s\n    go %s\npython %s", i, data, mine, theirs)
			}
		}
	}
	if wrong != 0 {
		t.Fatalf("%d cases disagree", wrong)
	}
	// A generator that stopped producing an answer would prove nothing about it.
	for _, name := range []string{"state  ", "state ok content", "state ok insertion", "state ok length", "state ok hash",
		"state short length", "state differs content", "loss", "formatted", "paced ", "paced changed", "paced lost", "paced unobserved",
		"paced unreadable", "paced caret", "paced left"} {
		if counts[name] < 3 {
			t.Fatalf("%q in %d cases: %v", name, counts[name], counts)
		}
	}
}
