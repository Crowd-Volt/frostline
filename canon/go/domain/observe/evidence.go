package observe

import (
	"encoding/json"
	"strings"
	"unicode/utf8"
)

// The run's last-action record (RUN/last-action.json): what the screen showed before the last input, as salted fingerprints, and
// where the last typed text went. wait-for --new and the typed-echo rule read it; the tap and type verbs write it.

// TypedScope is the editable surface the last typed text went into.
type TypedScope struct {
	PID       *int      `json:"pid"`
	IDHash    *string   `json:"id_hash"`
	LabelHash *string   `json:"label_hash"`
	Frame     []float64 `json:"f"`
	Secure    bool      `json:"secure"`
}

// ActionEvidence is a decoded last-action record.
type ActionEvidence struct {
	// Before counts the fingerprints of the named visible nodes before the input; nil when the screen was not read.
	Before     map[string]int
	TypedScope *TypedScope
	// Unread says what was not read of the screen before the input (TreeCut.Unread), empty for a whole screen.
	Unread string
	Salt   string
	Kind   string
	// EchoDigest is the typed text's fingerprint, empty when nothing was typed.
	EchoDigest string
	// Target is where the input went, nil when unknown.
	Target   []float64
	EchoSize int
}

// ParseActionEvidence decodes the record; the second value is false when there is none or it is not a record.
func ParseActionEvidence(body []byte) (*ActionEvidence, bool) {
	var raw struct {
		Before     map[string]int  `json:"before"`
		Unread     string          `json:"before_unread"`
		TypedScope *TypedScope     `json:"typed_scope"`
		Salt       string          `json:"salt"`
		Kind       string          `json:"kind"`
		Echo       json.RawMessage `json:"echo"`
		Target     []float64       `json:"target"`
	}
	if json.Unmarshal(body, &raw) != nil {
		return nil, false
	}
	evidence := &ActionEvidence{Before: raw.Before, Unread: raw.Unread, TypedScope: raw.TypedScope, Salt: raw.Salt, Kind: raw.Kind, Target: raw.Target}
	var echo []json.RawMessage
	if json.Unmarshal(raw.Echo, &echo) == nil && len(echo) == 2 {
		_ = json.Unmarshal(echo[0], &evidence.EchoSize)
		_ = json.Unmarshal(echo[1], &evidence.EchoDigest)
	}
	return evidence, true
}

// FreshNodes are the visible named nodes that were not on the screen before the input (each fingerprint is used up once) and
// whose text is not the typed text's echo.
func FreshNodes(nodes []Node, evidence *ActionEvidence) []Node {
	counts := make(map[string]int, len(evidence.Before))
	for key, n := range evidence.Before {
		counts[key] = n
	}
	out := make([]Node, 0, len(nodes))
	for i := range nodes {
		n := &nodes[i]
		if !shown(n) || NodeName(n) == "" {
			continue
		}
		key := EvidenceKey(NodeName(n), n.Class, n.Identifier, evidence.Salt)
		if counts[key] > 0 {
			counts[key]--
			continue
		}
		if evidence.EchoSize != 0 && echoes(n, evidence) {
			continue
		}
		out = append(out, *n)
	}
	return out
}

func echoes(n *Node, evidence *ActionEvidence) bool {
	for _, text := range [...]string{n.Label, n.Text, n.Value} {
		if text == "" {
			continue
		}
		runes := []rune(FoldLabel(text))
		for i := 0; i+evidence.EchoSize <= len(runes); i++ {
			if EvidenceDigest(evidence.Salt, string(runes[i:i+evidence.EchoSize])) == evidence.EchoDigest {
				return true
			}
		}
	}
	return false
}

// fieldClasses are the class words of an editable view (frostline_look.FIELD_CLASSES).
var fieldClasses = [...]string{"TextField", "TextView", "SearchField", "SecureText"}

func editable(n *Node) bool {
	if !on(n) || len(n.Frame) != 4 {
		return false
	}
	if n.Field || n.Secure || n.IsSecure {
		return true
	}
	for _, part := range fieldClasses {
		if strings.Contains(n.Class, part) {
			return true
		}
	}
	return false
}

func within(rect, scope []float64) bool {
	if len(rect) != 4 || len(scope) != 4 {
		return false
	}
	return scope[0]-2 <= rect[0] && scope[1]-2 <= rect[1] &&
		rect[0]+rect[2] <= scope[0]+scope[2]+2 && rect[1]+rect[3] <= scope[1]+scope[3]+2
}

func nodePID(n *Node) *int {
	if n.PID == 0 {
		return nil
	}
	pid := int(n.PID)
	return &pid
}

func samePID(a, b *int) bool { return a == nil && b == nil || a != nil && b != nil && *a == *b }

func textMatches(text, want string, contains bool) bool {
	return text != "" && (text == want || contains && strings.Contains(text, want))
}

// IsTypedEcho says a node is the text just typed into the field, echoed back: it sits in the field the text went into, and the
// label asked for matches only what was typed. nodes is the screen it was read in.
func IsTypedEcho(node *Node, evidence *ActionEvidence, label string, contains bool, nodes []Node) bool {
	scope := evidence.TypedScope
	if scope == nil || !samePID(nodePID(node), scope.PID) || !within(node.Frame, scope.Frame) {
		return false
	}
	found := false
	for i := range nodes {
		if e := &nodes[i]; editable(e) && samePID(nodePID(e), scope.PID) && within(e.Frame, scope.Frame) {
			found = true
			break
		}
	}
	if !found {
		return false
	}
	want, ident := FoldLabel(label), FoldLabel(node.Identifier)
	if textMatches(ident, want, contains) {
		return false
	}
	if scope.Secure {
		return secureEcho(node, evidence, want, ident, contains)
	}
	if evidence.EchoSize == 0 || want == "" {
		return false
	}
	matchedAny := false
	for _, name := range [...]string{FoldLabel(node.Label), FoldLabel(node.Text)} {
		if !textMatches(name, want, contains) {
			continue
		}
		matchedAny = true
		runes := []rune(name)
		var spans [][2]int
		for i := 0; i+evidence.EchoSize <= len(runes); i++ {
			if EvidenceDigest(evidence.Salt, string(runes[i:i+evidence.EchoSize])) == evidence.EchoDigest {
				spans = append(spans, [2]int{i, i + evidence.EchoSize})
			}
		}
		if len(spans) == 0 {
			return false
		}
		occurrences := [][2]int{{0, len(runes)}}
		if contains {
			occurrences = nil
			wantRunes := []rune(want)
			for pos := 0; pos+len(wantRunes) <= len(runes); pos++ {
				if string(runes[pos:pos+len(wantRunes)]) == want {
					occurrences = append(occurrences, [2]int{pos, pos + len(wantRunes)})
				}
			}
		}
		for _, o := range occurrences {
			covered := false
			for _, s := range spans {
				if s[0] <= o[0] && o[1] <= s[1] {
					covered = true
					break
				}
			}
			if !covered {
				return false
			}
		}
	}
	return matchedAny
}

func secureEcho(node *Node, evidence *ActionEvidence, want, ident string, contains bool) bool {
	scope := evidence.TypedScope
	if !node.Secure && !node.IsSecure {
		return false
	}
	if scope.IDHash != nil && EvidenceDigest(evidence.Salt, ident) != *scope.IDHash {
		return false
	}
	label := FoldLabel(node.Label)
	if scope.LabelHash != nil && EvidenceDigest(evidence.Salt, label) != *scope.LabelHash {
		return false
	}
	if textMatches(label, want, contains) || want == SecureFieldLabel {
		return false
	}
	return textMatches(FoldLabel(node.Text), want, contains)
}

// RuneLen is a string's length in code points.
func RuneLen(s string) int { return utf8.RuneCountInString(s) }
