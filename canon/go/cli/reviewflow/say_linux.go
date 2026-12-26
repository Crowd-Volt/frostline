package reviewflow

import (
	"fmt"
	"path/filepath"
	"regexp"
	"slices"
	"strings"

	"frostline/review"
)

// One is a difference as an agent reads it: what, where, and the two pictures to look at.
type One struct {
	ID       string        `json:"id"`
	Kind     review.Kind   `json:"kind"`
	What     string        `json:"what"`
	Says     string        `json:"says"`
	Was      string        `json:"was,omitempty"`
	Now      string        `json:"now,omitempty"`
	Screen   string        `json:"screen"`
	Rounds   []string      `json:"rounds,omitempty"` // only when not in the app as it comes
	Place    *review.Frame `json:"place,omitempty"`
	Pictures []string      `json:"pictures"`
}

// Build is one side in few words.
type Build struct {
	Named string `json:"named"`
	App   string `json:"app"`
}

// Summary is the answer in short. The whole of it is in the folder.
type Summary struct {
	Stopped    *review.Stop `json:"stopped,omitempty"`
	Cmd        string       `json:"cmd"`
	Name       string       `json:"name"`
	Says       string       `json:"says"`
	Folder     string       `json:"folder"`
	Device     string       `json:"device"`
	Kit        string       `json:"kit"`
	Proof      string       `json:"proof"`
	Before     Build        `json:"before"`
	After      Build        `json:"after"`
	Surprises  []One        `json:"surprises"`
	Asked      []One        `json:"asked"`
	Moved      []string     `json:"moved"` // only moved: a sentence each
	Unchanged  []string     `json:"unchanged"`
	Motions    []string     `json:"motions"`
	Times      []string     `json:"times"`
	NotLooked  []string     `json:"not_looked"`
	Unsure     []string     `json:"unsure,omitempty"`
	Recordings int          `json:"recordings"`
	OK         bool         `json:"ok"`
	SameBuild  bool         `json:"same_build,omitempty"`
}

func deref(s *string) string {
	if s == nil {
		return ""
	}
	return *s
}

func one(a *review.Answer, d *review.Difference, folder string) One {
	out := One{ID: d.ID, Kind: d.Kind, What: d.What, Says: d.Says, Was: d.Was, Now: d.Now, Place: d.After, Pictures: []string{}}
	if d.After == nil {
		out.Place = d.Before
	}
	if d.Screen >= 0 && d.Screen < len(a.Screens) {
		s := &a.Screens[d.Screen]
		out.Screen = s.Title
		for _, file := range []string{deref(s.Before), deref(s.After)} {
			if file != "" {
				out.Pictures = append(out.Pictures, filepath.Join(folder, file))
			}
		}
		if d.Shown != nil {
			out.Pictures = append(out.Pictures, filepath.Join(folder, *d.Shown))
		}
	}
	for _, r := range d.Rounds {
		if r == 0 {
			return out
		}
	}
	for _, r := range d.Rounds {
		out.Rounds = append(out.Rounds, a.Rounds[r])
	}
	return out
}

func many(n int, one, more string) string {
	if n == 1 {
		return "1 " + one
	}
	return fmt.Sprintf("%d %s", n, more)
}

func ms(v float64) string { return fmt.Sprintf("%.0f ms", v) }

// headline is the answer in one sentence.
func headline(a *review.Answer) string {
	surprises, asked, moved := a.Count(review.Surprise), a.Count(review.Asked), a.Count(review.OnlyMoved)
	if surprises+asked+moved == 0 {
		if a.Stopped != nil {
			return "The steps stopped at " + a.Stopped.Step + " on the " + map[string]string{"before": "old", "after": "new"}[a.Stopped.Side] + " version."
		}
		if len(a.Unsure) > 0 && a.After.Plays > 1 { // a script's own recordings are always one of each side
			return "No change is certain. " + a.Unsure[0]
		}
		return "Nothing changed."
	}
	var parts []string
	if surprises > 0 {
		parts = append(parts, many(surprises, "surprise", "surprises"))
	}
	if asked > 0 {
		parts = append(parts, many(asked, "change you asked for", "changes you asked for"))
	}
	if moved > 0 {
		parts = append(parts, many(moved, "thing only moved", "things only moved"))
	}
	if surprises == 0 {
		return "No surprise. " + strings.Join(parts, ", ") + "."
	}
	return strings.Join(parts, ", ") + "."
}

// Short is the answer for an agent.
func Short(a *review.Answer, folder string) *Summary {
	out := &Summary{OK: true, Cmd: "review", Name: a.Name, Says: headline(a), Folder: folder, Device: a.Device, Kit: a.Kit.Version, Proof: a.Proof.Says,
		Before: Build{a.Before.Named, a.Before.App}, After: Build{a.After.Named, a.After.App}, SameBuild: a.Before.App != "" && a.Before.App == a.After.App, Stopped: a.Stopped,
		Surprises: []One{}, Asked: []One{}, Moved: []string{}, Unchanged: a.Unchanged, Motions: []string{}, Times: []string{}, NotLooked: a.NotLooked, Unsure: a.Unsure,
		Recordings: len(a.Before.Kept) + len(a.After.Kept)}
	for i := range a.Differences {
		d := &a.Differences[i]
		switch d.Group {
		case review.Surprise:
			out.Surprises = append(out.Surprises, one(a, d, folder))
		case review.Asked:
			out.Asked = append(out.Asked, one(a, d, folder))
		case review.OnlyMoved:
			out.Moved = append(out.Moved, d.What+": "+d.Says)
		case review.Restless, review.SameGroup:
		}
	}
	for i := range a.Motions {
		m := &a.Motions[i]
		if m.Before != nil && m.After != nil && m.After.Glide+m.Before.Glide > 0 {
			out.Motions = append(out.Motions, fmt.Sprintf("to %s: %s, was %s (%s)", a.Screens[m.Screen].Title, ms(m.After.Glide), ms(m.Before.Glide), m.Group))
		}
	}
	for i := range a.Times {
		t := &a.Times[i]
		out.Times = append(out.Times, fmt.Sprintf("to %s: %s, was %s (%s)", t.What, ms(t.After.Middle), ms(t.Before.Middle), map[bool]string{true: "slower", false: "no clear difference"}[t.Slower]))
	}
	return out
}

// Text is the answer for a person at a terminal.
func Text(a *review.Answer, folder string) string {
	s := Short(a, folder)
	out := []string{s.Name + ": " + s.Says}
	if s.SameBuild {
		out = append(out, "Both sides are the same build.")
	}
	part := func(title string, list []One) {
		if len(list) == 0 {
			return
		}
		out = append(out, "", title)
		for i := range list {
			d := &list[i]
			where := "on “" + d.Screen + "”"
			if len(d.Rounds) > 0 {
				where += ", only in " + strings.Join(d.Rounds, " and ")
			}
			out = append(out, "  "+theirs(d)+". "+d.Says+"  ("+where+")")
			if len(d.Pictures) > 0 {
				out = append(out, "      "+strings.Join(d.Pictures, "  "))
			}
		}
	}
	part("Surprises", s.Surprises)
	part("You asked for", s.Asked)
	if a.Stopped != nil {
		out = append(out, "", "The "+map[string]string{"before": "old", "after": "new"}[a.Stopped.Side]+" version stopped at "+a.Stopped.Step+": "+a.Stopped.Says)
		if on := a.Stopped.OnScreen; len(on) > 0 {
			out = append(out, "On its screen then: "+strings.Join(on[:min(len(on), 6)], ", ")+".")
		}
	}
	if len(s.Unchanged) > 0 {
		out = append(out, "", "Nothing changed at: "+strings.Join(s.Unchanged, ", ")+". Is the name right, and is it on a screen the steps come by?")
	}
	for _, u := range s.Unsure {
		out = append(out, "", u)
	}
	out = append(out, "", "Not looked at: "+strings.Join(s.NotLooked, ", ")+".", s.Before.Named+" ("+short(s.Before.App)+") against "+s.After.Named+" ("+short(s.After.App)+") on "+s.Device+", Frostline "+s.Kit+".",
		"The whole answer with its pictures and "+many(s.Recordings, "recording", "recordings")+": "+folder)
	return strings.Join(out, "\n")
}

var ours = regexp.MustCompile(`^(?:\d+ things|The spacing changed|The whole screen|Moving to .*)$`) //nolint:gochecknoglobals // a constant pattern

// theirs is what a difference is about, in quotes when the words are the app's: a label may read like a sentence of this answer.
func theirs(d *One) string {
	if slices.Contains([]review.Kind{review.Crash, review.Failed, review.Stopped, review.Flash, review.Slower}, d.Kind) || ours.MatchString(d.What) {
		return d.What
	}
	return "“" + strings.NewReplacer("“", "‘", "”", "’").Replace(d.What) + "”"
}

func short(sum string) string {
	sum = strings.TrimPrefix(sum, "sha256:")
	return sum[:min(len(sum), 12)]
}
