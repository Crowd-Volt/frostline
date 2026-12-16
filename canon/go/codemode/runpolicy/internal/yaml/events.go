// Package yaml is PyYAML's reader, scanner and parser (yaml/reader.py, scanner.py, parser.py of PyYAML 6.0.1, MIT, see LICENSE)
// ported to Go line for line: a YAML text read into the parse events PyYAML yields for it, and refused where PyYAML refuses it.
// The composer and the constructor are the caller's: this package says nothing about what a node means.
package yaml

import "errors"

// Kind is one parse event's kind.
type Kind int

// The event kinds, as PyYAML names them (StreamStartEvent, ...).
const (
	StreamStart Kind = iota
	StreamEnd
	DocumentStart
	DocumentEnd
	Alias
	Scalar
	SequenceStart
	SequenceEnd
	MappingStart
	MappingEnd
)

// Event is one parse event.
type Event struct {
	Anchor string // the anchor a node defines, or the one an alias names
	Tag    string // the node's tag with its handle expanded (!! is tag:yaml.org,2002:), "" when it has none
	Value  string // a scalar's text
	Kind   Kind
	// PlainImplicit is PyYAML's implicit[0] for a scalar (a plain scalar with no tag, or the tag `!`): its tag is resolved from its
	// text. QuotedImplicit is implicit[1]: a non-plain scalar with no tag.
	PlainImplicit, QuotedImplicit bool
	// Implicit is a collection start's: it has no tag.
	Implicit bool
}

// ErrSyntax wraps every reason a text is not YAML.
var ErrSyntax = errors.New("not readable YAML")

// Events parses text into its events, from StreamStart to StreamEnd; an error when PyYAML would not read it.
func Events(text string) ([]Event, error) {
	s, err := newScanner(text)
	if err != nil {
		return nil, err
	}
	p := &parser{s: s}
	p.state = p.parseStreamStart
	var out []Event
	for p.state != nil {
		event, err := p.state()
		if err != nil {
			return nil, err
		}
		out = append(out, event)
	}
	return out, nil
}
