// Package review compares two builds of an app by the recordings of the same steps on both: what was asked for, what is a surprise, what
// only moved, what got slower. It plays nothing itself: cli/reviewflow does.
//
// The rules began in flow-review's src/sort.ts and src/evidence.ts (MIT, Copyright (c) 2026 the flow-review authors).
package review

import (
	"encoding/json"
	"errors"
	"fmt"
)

// Format names the answer's shape. A reader leaves alone what it does not know.
const Format = "frostline.review-answer/1"

// Group is what a difference means for the change.
type Group string

// The groups. Go by the group and not by the kind: a spacing change is of the kind moved, and a surprise.
const (
	Surprise  Group = "surprise"
	Asked     Group = "asked"
	OnlyMoved Group = "moved"    // another place only, or something lies over it
	Restless  Group = "restless" // it comes and goes by itself on the old side too
	SameGroup Group = "same"     // a motion nobody would tell from the old one
)

// The kinds that no picture shows by itself.
const (
	Crash    Kind = "crash"    // the app ended
	Failed   Kind = "error"    // a red error screen, or an error the app reported
	NoEffect Kind = "noeffect" // a button that did something and now does nothing
	Slower   Kind = "slower"
	Flash    Kind = "flash" // a screen on the way that the old version never shows
)

// asks is whether somebody can have asked for a difference of this kind.
func asks(k Kind) bool {
	return k != Crash && k != Failed && k != NoEffect && k != Slower && k != Stopped && k != Flash
}

// Sum is the sha256 of some content, as "sha256:HEX".
type Sum string

// TakeID is the id of a kept recording.
type TakeID string

// Difference is one thing that is not the same.
type Difference struct {
	Before  *Frame   `json:"before"` // where on that side's picture, in points; null when it is not there
	After   *Frame   `json:"after"`
	Shown   *string  `json:"shown,omitempty"` // a flash: the picture that stood there, beside those of the screen
	ID      string   `json:"id"`
	Group   Group    `json:"group"`
	Kind    Kind     `json:"kind"`
	What    string   `json:"what"` // what a person would call it
	Says    string   `json:"says"` // one sentence for a person
	Was     string   `json:"was"`
	Now     string   `json:"now"`
	Names   []string `json:"names"`   // every name somebody could use for it
	Screens []int    `json:"screens"` // all that show it, by their place in the answer's screens
	Rounds  []int    `json:"rounds"`  // the rounds that show it, by their place in the answer's rounds
	Screen  int      `json:"screen"`
	// Once: only the new version did it, in one play and not in another. What is restless without it is the old version's own doing.
	Once bool `json:"once,omitempty"`
}

// ScreenRow is one screen the steps came by.
type ScreenRow struct {
	Before *string     `json:"before"` // a picture's file, null when that side never came there
	After  *string     `json:"after"`
	Title  string      `json:"title"`
	Into   string      `json:"into"`         // the step that led to it
	By     *Touch      `json:"by,omitempty"` // and what its tap landed on, on the screen before
	Words  [2][]string `json:"words"`        // what can be read on it, old and new, in the order of the tree: for whoever gives it a name
}

// Touch is what a tap landed on: where the finger was, and the smallest thing with a name or words there, as the new version has it.
type Touch struct {
	Frame *Frame     `json:"frame"` // null when nothing with a name was there
	Label string     `json:"label"` // its own words, empty when it has none
	Point [2]float64 `json:"point"`
}

// MotionFrame is one picture on the way: ms since the motion's start on the app's own clock, and the picture's file. In JSON it is
// [16.7, "pictures/m1b001.png"].
type MotionFrame struct {
	File string
	MS   float64
}

// MarshalJSON writes the pair.
func (f MotionFrame) MarshalJSON() ([]byte, error) {
	file, err := json.Marshal(f.File)
	if err != nil {
		return nil, fmt.Errorf("name a picture: %w", err)
	}
	return []byte("[" + number(f.MS) + "," + string(file) + "]"), nil
}

// UnmarshalJSON reads the pair.
func (f *MotionFrame) UnmarshalJSON(data []byte) error {
	var pair [2]json.RawMessage
	err := json.Unmarshal(data, &pair)
	if err == nil {
		err = errors.Join(json.Unmarshal(pair[0], &f.MS), json.Unmarshal(pair[1], &f.File))
	}
	if err != nil {
		return fmt.Errorf("read a picture of a motion: %w", err)
	}
	return nil
}

// MotionSide is how the screen moved on one side.
type MotionSide struct {
	// Recording is the play frame by frame this was read from, and Starts and Ends where the motion lies on its own clock (present_ns / 1e6).
	Recording TakeID        `json:"recording"`
	Frames    []MotionFrame `json:"frames"`
	Curve     []Step        `json:"curve"`
	Starts    float64       `json:"starts_ms"`
	Ends      float64       `json:"ends_ms"`
	Glide     float64       `json:"glide_ms"`
	Settles   float64       `json:"settles_ms"`
}

// MotionRow is how one input's screen moved on both sides, read frame by frame.
type MotionRow struct {
	Before *MotionSide `json:"before"`
	After  *MotionSide `json:"after"`
	What   string      `json:"what"`
	Group  Group       `json:"group"`
	Screen int         `json:"screen"` // the screen it ends on
	// Stepped is whether it was read frame by frame. A motion that is the same on both sides as it comes needs no such play.
	Stepped bool `json:"stepped"`
}

// Spread is how long something took over several plays.
type Spread struct {
	Middle float64 `json:"middle_ms"`
	Low    float64 `json:"low_ms"`
	High   float64 `json:"high_ms"`
	Plays  int     `json:"plays"`
}

// TimeRow is the time from a tap to the page it leads to, on both sides.
type TimeRow struct {
	What   string `json:"what"`
	Says   string `json:"says"`
	Before Spread `json:"before"`
	After  Spread `json:"after"`
	Screen int    `json:"screen"`
	Slower bool   `json:"slower"`
}

// Stop is a side that did not get to the end of the steps.
type Stop struct {
	Side     string   `json:"side"` // before or after
	Step     string   `json:"step"`
	Why      string   `json:"why"` // crash, error or step
	Says     string   `json:"says"`
	OnScreen []string `json:"on_screen"`
	Screen   int      `json:"screen"`
}

// Kept is one kept recording: enough to find it and to see that it is the same one.
type Kept struct {
	ID      TakeID `json:"id"`
	SHA256  Sum    `json:"sha256"`
	File    string `json:"file,omitempty"`
	Round   int    `json:"round"`
	Play    int    `json:"play"`
	Take    int    `json:"take"`
	Stepped bool   `json:"stepped"`
}

// Side is one of the two builds and what was kept of its plays.
type Side struct {
	App      string `json:"app"`             // the sum of the build the phone ran, with its name, as Frostline read it
	Files    Sum    `json:"files,omitempty"` // the sum over its files alone, which anyone can make from the build
	Named    string `json:"named"`
	BundleID string `json:"bundle_id"`
	Kept     []Kept `json:"kept"`
	Plays    int    `json:"plays"`
}

// Kit is the Frostline that played it.
type Kit struct {
	Version string `json:"version"`
	Digest  Sum    `json:"digest,omitempty"`
}

// Steps is the file with the steps.
type Steps struct {
	File   string `json:"file"`
	SHA256 Sum    `json:"sha256"`
	Count  int    `json:"count"`
}

// Proof says how much a reader can trust that the pictures are of these two builds.
type Proof struct {
	Level string `json:"level"`
	Says  string `json:"says"`
}

// Answer is what a change did to an app, for one path through it.
type Answer struct {
	way         map[string][]byte // pictures of what stood on the way, by the names the differences give them
	Stopped     *Stop             `json:"stopped"`
	Kit         Kit               `json:"kit"`
	Proof       Proof             `json:"proof"`
	Format      string            `json:"format"`
	Name        string            `json:"name"`
	Created     string            `json:"created"`
	Device      string            `json:"device"`
	Log         string            `json:"log"`
	Steps       Steps             `json:"steps"`
	Plays       Sum               `json:"plays,omitempty"` // of takes/plays.json: what each play did
	Meant       []string          `json:"meant"`
	Unchanged   []string          `json:"unchanged"` // names in Meant where nothing changed
	Rounds      []string          `json:"rounds"`
	Screens     []ScreenRow       `json:"screens"`
	Differences []Difference      `json:"differences"`
	Ran         [][]string        `json:"ran,omitempty"` // what the new app itself says ran, by the screen it ran on the way to
	Motions     []MotionRow       `json:"motions"`
	Times       []TimeRow         `json:"times"`
	NotLooked   []string          `json:"not_looked"`
	Unsure      []string          `json:"unsure"` // what could not be looked at twice
	Before      Side              `json:"before"`
	After       Side              `json:"after"`
	Points      [2]int            `json:"points"`
	looked      bool              // some input's motion was read, or there is none
	single      bool              // each version was played once, so what comes only now and then was not looked for
	unread      bool              // some motion was not read frame by frame, and does not look the same as it comes
}

// Count is how many differences are in a group.
func (a *Answer) Count(g Group) int {
	n := 0
	for i := range a.Differences {
		if a.Differences[i].Group == g {
			n++
		}
	}
	return n
}
