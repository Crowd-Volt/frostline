//go:build linux

package reviewflow

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"time"

	"frostline/codemode/artifacts"
	"frostline/review"
)

const (
	maxAsked = 512 << 10
	maxPairs = 40 // recordings of one side
	// returnSlack is what a waiting call keeps of its script's time to answer in.
	returnSlack = 3 * time.Second
)

// Asked is one review.compare or review.flow of a script, as its broker sends it.
type Asked struct {
	Action    string   `json:"action"` // compare or flow
	Name      string   `json:"name"`
	Source    string   `json:"source"` // flow: the function's own source text
	BeforeApp string   `json:"before_app"`
	AfterApp  string   `json:"after_app"`
	Before    []string `json:"before"` // compare: ids of kept recordings, in the order of the steps
	After     []string `json:"after"`
	Meant     []string `json:"meant"`
	Times     int      `json:"times"`
	Wait      float64  `json:"wait"` // seconds until the script's own end
	Dark      bool     `json:"dark"`
	LargeText bool     `json:"large_text"`
	Image     bool     `json:"image"`
	Still     bool     `json:"still"`
}

// picture is a picture for whoever reads the script's answer.
type picture struct {
	Label string `json:"label"`
	Data  []byte `json:"data"`
}

// Call answers one Asked from in: one JSON line on the host's stdout, as every command of a script does.
func Call(ctx context.Context, h *Host, in io.Reader) int {
	h.JSON = true
	data, err := io.ReadAll(io.LimitReader(in, maxAsked+1))
	var asked Asked
	if err == nil && len(data) > maxAsked {
		err = usage("the steps are too long: at most %d KiB", maxAsked>>10)
	}
	if err == nil {
		decoder := json.NewDecoder(bytes.NewReader(data))
		decoder.DisallowUnknownFields()
		if wrong := decoder.Decode(&asked); wrong != nil {
			err = usage("a review could not read its request: %v", wrong)
		}
	}
	var folder string
	if err == nil {
		switch asked.Action {
		case "compare":
			folder, err = compareKept(&asked)
		case "flow":
			folder, err = playAsked(ctx, h, &asked)
		default:
			err = usage("review has compare and flow, not %q", asked.Action)
		}
	}
	var a *review.Answer
	if err == nil {
		a, err = Read(folder)
	}
	if err != nil || a == nil {
		return h.refuse(err)
	}
	out := struct {
		*Summary
		Images []picture `json:"images,omitempty"`
	}{Summary: Short(a, folder)}
	if asked.Image {
		out.Images = shown(a, folder)
	}
	line, err := json.Marshal(out)
	if err != nil {
		return h.refuse(err)
	}
	_, _ = fmt.Fprintln(h.Stdout, string(line))
	return exitAnswer
}

// shown are the two pictures of the screen with the first surprise, or with the first change that was asked for.
func shown(a *review.Answer, folder string) []picture {
	at := slices.IndexFunc(a.Differences, func(d review.Difference) bool { return d.Group == review.Surprise })
	if at < 0 {
		at = slices.IndexFunc(a.Differences, func(d review.Difference) bool { return d.Group == review.Asked })
	}
	if at < 0 || a.Differences[at].Screen < 0 || a.Differences[at].Screen >= len(a.Screens) {
		return nil
	}
	s := &a.Screens[a.Differences[at].Screen]
	var out []picture
	for i, file := range []string{deref(s.Before), deref(s.After)} {
		// #nosec G304 -- a picture of the answer this process just wrote
		if data, err := os.ReadFile(filepath.Join(folder, file)); file != "" && err == nil {
			out = append(out, picture{Label: []string{"before", "after"}[i] + ": " + s.Title, Data: data})
		}
	}
	return out
}

// playAsked is review.flow: the same job as `frostline review`, with a script's own function as the steps.
func playAsked(ctx context.Context, h *Host, asked *Asked) (string, error) {
	r := &Request{Name: review.Plain(asked.Name, 80), Before: build(asked.BeforeApp, h.Cwd), After: build(asked.AfterApp, h.Cwd), Meant: append([]string{}, asked.Meant...),
		Rounds: []string{}, Times: asked.Times, Still: asked.Still, SHA256: strings.TrimPrefix(string(review.SumOf([]byte(asked.Source))), "sha256:"),
		Steps: Steps{Name: asked.Name, Body: asked.Source, Count: strings.Count(asked.Source, "d.")}}
	if r.Name == "" {
		return "", usage("a review has a name first: what the steps do, in a few words")
	}
	if asked.Dark {
		r.Rounds = append(r.Rounds, review.Dark)
	}
	if asked.LargeText {
		r.Rounds = append(r.Rounds, review.LargeText)
	}
	if err := r.check(); err != nil {
		return "", err
	}
	wait := time.Duration(asked.Wait*float64(time.Second)) - returnSlack
	if wait < time.Second {
		return "", usage("the script has no time left for a review: start it in a run of its own")
	}
	job, err := r.job(ctx, h)
	if err != nil {
		return "", err
	}
	return job.Await(ctx, h, wait, func(string) {})
}

// compareKept is review.compare: recordings a script made and kept, sorted as a review's own.
func compareKept(asked *Asked) (string, error) {
	switch {
	case len(asked.Before) == 0 || len(asked.Before) != len(asked.After):
		return "", usage("compare takes as many recordings of the new side as of the old, one for each step in order, and at least one")
	case len(asked.Before) > maxPairs:
		return "", usage("compare takes at most %d recordings of a side", maxPairs)
	}
	root, err := storeRoot()
	if err != nil {
		return "", err
	}
	job, err := folderOf("compare")
	if err != nil {
		return "", err
	}
	p := &player{job: job, r: &Request{Name: review.Plain(pick(asked.Name, "Recordings of a script"), 80), Meant: asked.Meant}, began: time.Now(), rounds: []*review.Round{{}},
		proof: &review.Proof{Level: "kept", Says: "The script made these recordings and says which side each is of. They do not name a build."}}
	for side, ids := range [][]string{asked.Before, asked.After} {
		p.sides[side] = review.Side{Named: []string{"before", "after"}[side], Kept: []review.Kept{}}
		out := &played{Played: &review.Played{Recorded: true}}
		for i, id := range ids {
			data, wrong := artifacts.Whole(root, id)
			if wrong != nil {
				return "", usage("the recording %s of the %s side is not in your store: keep it with d.record({ layers: true, keep: true, ... }) and pass its artifact",
					review.Plain(id, 40), []string{"old", "new"}[side])
			}
			take, wrong := review.ReadTake(bytes.NewReader(data))
			if wrong != nil {
				return "", usage("the recording %s cannot be compared (%v): record it with layers: true and keep: true", review.Plain(id, 40), wrong)
			}
			out.Takes = append(out.Takes, take)
			out.Inputs = append(out.Inputs, review.Input{Verb: "step", Target: fmt.Sprint(i + 1)})
			out.kept, out.sums, out.files = append(out.kept, review.TakeID(id)), append(out.sums, review.SumOf(data)), append(out.files, data)
		}
		p.keep(side, 0, out)
	}
	p.r.Steps.Count = len(asked.Before)
	answer, _, err := review.Judge(orNone(asked.Meant), p.rounds)
	if err != nil {
		return "", fmt.Errorf("sort the differences: %w", err)
	}
	p.unsure = append(p.unsure, "Each side was recorded once, so a difference here may be one that comes and goes by itself. review.flow plays both sides twice.")
	err = p.write(answer)
	job.finish(err)
	return job.Out(), err
}

// folderOf makes a new folder among the reviews.
func folderOf(what string) (*Job, error) {
	base, err := jobsFolder()
	if err != nil {
		return nil, err
	}
	if err := os.MkdirAll(base, 0o700); err != nil {
		return nil, fmt.Errorf("make a review's folder: %w", err)
	}
	clearOld(base)
	var name [8]byte
	_, _ = rand.Read(name[:])
	job := &Job{Dir: filepath.Join(base, what+"-"+hex.EncodeToString(name[:]))}
	if err := os.Mkdir(job.Dir, 0o700); err != nil {
		return nil, fmt.Errorf("make a review's folder: %w", err)
	}
	return job, nil
}

func orNone(list []string) []string {
	if list == nil {
		return []string{}
	}
	return list
}
