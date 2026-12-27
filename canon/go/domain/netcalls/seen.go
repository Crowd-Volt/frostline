package netcalls

import (
	"encoding/json"
	"fmt"
	"math"
	"slices"
	"strconv"
	"strings"
)

// Seen is the observer's answer: the calls it kept and what it knows of but does not see. Code in the device wrote it.
type Seen struct {
	Call       *Full           `json:"call"`
	Status     string          `json:"status"`
	Web        json.RawMessage `json:"web"` // true, false, or "busy" when the main thread did not answer
	Missing    []string        `json:"missing"`
	Calls      []Call          `json:"calls"`
	Others     []Other         `json:"others"`
	Sockets    []string        `json:"sockets"`
	Refused    []int           `json:"refused"` // the fakes just read whose pattern the phone does not take
	Since      float64         `json:"since"`
	Ever       int64           `json:"ever"`
	OtherCount int64           `json:"other_count"`
	Began      bool            `json:"began"`      // this very question began the record
	FromStart  bool            `json:"from_start"` // the record holds the app's first call
}

// Call is one leg of one call: a redirect is a leg of its own.
type Call struct {
	Error    *CallError `json:"error"`
	Method   string     `json:"method"`
	URL      string     `json:"url"`
	Kind     string     `json:"kind"`
	N        int64      `json:"n"`
	Leg      int64      `json:"leg"`
	Status   int64      `json:"status"`
	Size     int64      `json:"size"`
	SentSize int64      `json:"sent_size"`
	Fake     int64      `json:"fake"`
	Begin    float64    `json:"begin"`
	End      float64    `json:"end"`
	Done     bool       `json:"done"`
	Cache    bool       `json:"cache"`
}

// CallError is the system's error for a call.
type CallError struct {
	Domain string `json:"domain"`
	Text   string `json:"text"`
	Code   int64  `json:"code"`
}

// Other is something that asks the network past the record: a web socket or a background session.
type Other struct {
	Kind string `json:"kind"`
	URL  string `json:"url"`
}

// Full is a call with its headers and bodies.
type Full struct {
	Asked   map[string]string `json:"asked"`
	Got     map[string]string `json:"got"`
	Address string            `json:"address"`
	Sent    []byte            `json:"sent"`
	Body    []byte            `json:"body"`
	Call
	SentStream    bool `json:"sent_stream"`
	BodyCut       bool `json:"body_cut"`
	SentCut       bool `json:"sent_cut"`
	BodiesDropped bool `json:"bodies_dropped"`
}

// CanFake says that every step a fake needs is there: the observer found the runtime's classes as it knows them.
func (s *Seen) CanFake() bool {
	return !slices.ContainsFunc(s.Missing, func(step string) bool {
		return strings.Contains(step, "rotocolClasses") || strings.Contains(step, "_onqueue_resume") && strings.Contains(step, "Local")
	})
}

// ID is the call's name in an answer: 7, and 7.1 for the first redirect of call 7.
func (c *Call) ID() string {
	if c.Leg == 0 {
		return strconv.FormatInt(c.N, 10)
	}
	return fmt.Sprintf("%d.%d", c.N, c.Leg)
}

// ParseID reads a call's name.
func ParseID(id string) (n, leg int64, ok bool) {
	head, tail, more := strings.Cut(strings.TrimPrefix(strings.TrimSpace(id), "#"), ".")
	n, err := strconv.ParseInt(head, 10, 64)
	if err != nil || n < 1 {
		return 0, 0, false
	}
	if more {
		if leg, err = strconv.ParseInt(tail, 10, 32); err != nil || leg < 0 {
			return 0, 0, false
		}
	}
	return n, leg, true
}

// Failed says that the app got no answer, or one that says no (status 400 and up).
func (c *Call) Failed() bool { return c.Error != nil || c.Status >= 400 }

// MS is how long the call took, false while it runs.
func (c *Call) MS() (float64, bool) {
	ms := (c.End - c.Begin) * 1000
	if !c.Done || math.IsNaN(ms) || math.IsInf(ms, 0) || ms < 0 {
		return 0, false
	}
	return math.Round(ms*10) / 10, true
}

// Line is the error in a line.
func (e *CallError) Line(v *Veil) string {
	domain := e.Domain
	if domain == "NSURLErrorDomain" {
		for _, f := range failures {
			if int64(f.Code) == e.Code {
				return fmt.Sprintf("%d %s: %s", e.Code, f.Name, v.Text(e.Text))
			}
		}
	}
	return fmt.Sprintf("%s %d: %s", v.Text(domain), e.Code, v.Text(e.Text))
}

// Asked is the addresses that the app asked, without their queries, each once and the newest first, at most most of them: what a fake
// that nobody met might have been meant for.
func (s *Seen) Asked(v *Veil, most int) []string {
	out := []string{}
	for i := len(s.Calls) - 1; i >= 0 && len(out) < most; i-- {
		call := &s.Calls[i]
		address := call.URL
		if end := strings.IndexAny(address, "?#"); end >= 0 {
			address = address[:end]
		}
		if line := v.Text(call.Method + " " + address); !slices.Contains(out, line) {
			out = append(out, line)
		}
	}
	return out
}

// NotSeen says in sentences what asks the network past the record, for the app as it is now.
func (s *Seen) NotSeen(v *Veil) []string {
	out := []string{}
	kinds := map[string][]string{}
	for i := range s.Others {
		if other := &s.Others[i]; len(kinds[other.Kind]) < 3 {
			kinds[other.Kind] = append(kinds[other.Kind], v.Text(other.URL))
		}
	}
	if list := kinds["websocket"]; len(list) != 0 {
		out = append(out, "web sockets of the app are neither shown nor faked: "+strings.Join(list, ", "))
	}
	if list := kinds["background"]; len(list) != 0 {
		out = append(out, "calls of a background session are neither shown nor faked: "+strings.Join(list, ", "))
	}
	if len(s.Sockets) != 0 {
		out = append(out, fmt.Sprintf("the app holds %d open connection(s) past URLSession, neither shown nor faked (a library's own socket, Dart's HTTP, "+
			"Network.framework, or a call from before the record): %s", len(s.Sockets), strings.Join(first(s.Sockets, 3), ", ")))
	}
	switch strings.TrimSpace(string(s.Web)) {
	case "true":
		out = append(out, "a web view is on screen: what the page itself loads is neither shown nor faked")
	case `"busy"`:
		out = append(out, "the app's main thread is busy, so nobody looked for a web view")
	}
	if len(s.Missing) != 0 {
		out = append(out, "this iOS runtime takes some steps in another way, so some calls may be missing: "+strings.Join(first(s.Missing, 3), ", "))
	}
	return out
}

func first(list []string, most int) []string {
	out := []string{}
	for _, item := range list {
		if len(out) == most {
			break
		}
		out = append(out, printable(item))
	}
	return out
}
