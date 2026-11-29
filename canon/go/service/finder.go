package service

import (
	"context"
	"encoding/json"

	"frostline/domain/observe"
	"frostline/ports"
)

// What a Go verb that acts on a label shares with `find`, which searches for it: the search's question, its answer and its
// failures. The search is the observe family's, the verb the input family's, and neither imports the other.

// SeekQuery is what `find` looks for, and what a verb that acts on what it finds asks for.
type SeekQuery struct {
	Label     string
	ScrollDir string
	// Wait is how long to keep looking, in app seconds.
	Wait float64
	// Scroll is how many pages to scroll when the screen shows no match.
	Scroll                  int64
	Contains, Drawn, Unique bool
}

// Found is what a search found.
type Found struct {
	// Report says how a scroll went, nil when none was asked for or needed.
	Report *observe.ScrollReport
	// Drawn says, for each match, whether it holds ink (only asked for with Drawn).
	Drawn map[observe.NodeID]bool
	// Hits are the indexes of the matching nodes of Screen.
	Hits   []int
	Screen ports.Screen
	// ByOCR says no match held ink at the end of the wait and the OCR of the frame showed the label.
	ByOCR bool
}

// SeekField is one member a failure carries beside its message.
type SeekField struct {
	Key   string
	Value json.RawMessage
}

// SeekFailure is a search that did not find, in the CLI's words: the error's name, its exit status, its message, and the members
// the answer carries.
type SeekFailure struct {
	Kind, Message string
	Fields        []SeekField
	Exit          int
}

// Finder is find's search, for a verb that acts on what it finds.
type Finder interface {
	// Seek looks for the query's label on the screen the observer reads: waiting for it, with Drawn until it holds ink, and
	// scrolling to it. It does not decide what none or many matches are: NoMatch and Ambiguous say so in find's words.
	Seek(ctx context.Context, request *Request, obs ports.Observer, query SeekQuery) (Found, *SeekFailure)
	// NoMatch is the failure of a search that found nothing.
	NoMatch(label string, found *Found) *SeekFailure
	// Ambiguous is the failure of a search for one match that found several.
	Ambiguous(found *Found) *SeekFailure
}
