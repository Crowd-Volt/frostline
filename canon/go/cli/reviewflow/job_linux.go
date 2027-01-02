//go:build linux

package reviewflow

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"

	"frostline/codemode/run"
	"frostline/codemode/runverbs"
	"frostline/domain/nextstep"
	"frostline/internal/sampler"
	"frostline/review"
)

// Request is one review as it was asked for. The same request is the same job: a call that ended before its job finds it again by it.
type Request struct {
	Name   string   `json:"name"`
	Before string   `json:"before"` // an added app's name, or the path of a build
	After  string   `json:"after"`
	File   string   `json:"file"` // the flow's name, for a person
	SHA256 string   `json:"sha256"`
	Meant  []string `json:"meant"`
	Rounds []string `json:"rounds"` // further ones: dark, large text, a slow connection
	// Builds are the sums over the files of Before and After when it was asked for. A name and a path stay the same when the app is built again.
	Builds [2]string `json:"builds"`
	Steps  Steps     `json:"steps"`
	Times  int       `json:"times"` // plays of each side for the time from a tap to the page, 0: only when it seems slower
	Still  bool      `json:"still"` // no play frame by frame, so nothing about how the screens move
}

// Limits of a request.
const (
	maxMeant = 20
	maxTimes = 15
	// timePlays is how many plays of each side say that something is slower.
	timePlays = 5
	// roomWait is how long a review waits for room that others on this account hold.
	roomWait  = 8 * time.Minute
	roomRetry = 10 * time.Second
	// maxLosses is how many phones may end under one play before the review gives up.
	maxLosses = 2
	// lateBudget is how old a review may be and still play both sides again only to see whether a tap got slower: that is the longest part of
	// it, and on a busy machine it says least.
	lateBudget = 6 * time.Minute
	// jobLimit bounds one review, and keepJobs is how many finished ones stay.
	jobLimit = 55 * time.Minute
	keepJobs = 30
	keepSize = 2 << 30
)

// notTimed is what an answer says then: neither that something is slower nor that nothing is.
const notTimed = "A tap seemed to take longer, and whether it does was not measured: the machine was too busy."

func (r *Request) check() error {
	switch {
	case r.Before == "" || r.After == "":
		return usage("a review needs two builds: BEFORE and AFTER, each an added app's name (frostline app list) or the path of a .app")
	case strings.HasPrefix(r.Before, "-") || strings.HasPrefix(r.After, "-"):
		return usage("a build is an added app's name or the path of a .app")
	case len(r.Meant) > maxMeant:
		return usage("--meant names at most %d things", maxMeant)
	case r.Times < 0 || r.Times > maxTimes:
		return usage("--times is 1 to %d plays of each side", maxTimes)
	case strings.TrimSpace(r.Steps.Body) == "":
		return usage("a review needs steps: --flow FILE")
	}
	for _, m := range r.Meant {
		if strings.TrimSpace(m) == "" || len(m) > 200 {
			return usage("--meant names a label or an id, as it is on the screen")
		}
	}
	for _, round := range r.Rounds {
		if round != review.Dark && round != review.LargeText && round != review.Slow {
			return usage("a review can be played once more in dark, in large text and on a slow connection, not in %q", round)
		}
	}
	return nil
}

// added is one of the account's apps, as `frostline app list` names it.
type added struct {
	Name string `json:"name"`
	Path string `json:"path"`
}

// builds notes which two builds a request is about. Without it a review that ended after its caller had gone would answer for the next
// build of the same name.
func (r *Request) builds(ctx context.Context, front Front) error {
	var listed struct {
		Apps []added `json:"apps"`
	}
	for side, app := range []string{r.Before, r.After} {
		path := app
		if !strings.Contains(app, "/") {
			if listed.Apps == nil {
				if err := ask(ctx, front, "Reading the list of your apps", &listed, "", "app", "list"); err != nil {
					return err
				}
			}
			n := slices.IndexFunc(listed.Apps, func(a added) bool { return a.Name == app })
			if n < 0 || listed.Apps[n].Path == "" {
				continue // an app of iOS itself, which stays the same; any other name the phone refuses
			}
			own, err := ofAccount(listed.Apps[n].Path)
			if err != nil {
				return err
			}
			path = own
		}
		sum, err := filesSum(path)
		if err != nil {
			return usage("the build %s cannot be read: %v", app, err)
		}
		r.Builds[side] = string(sum)
	}
	return nil
}

// phonesState is the account's state folder as its phones see it, and as a one-person install's `app list` names what lies in it.
const phonesState = "/var/lib/frostline/"

// ofAccount is where the account itself finds a file that `app list` names. Outside of the phones' view that place is shut.
func ofAccount(path string) (string, error) {
	rest, inside := strings.CutPrefix(path, phonesState)
	if _, err := os.Lstat(path); !inside || err == nil {
		return path, nil
	}
	state, err := run.StateDir()
	if err != nil {
		return "", fmt.Errorf("the account's state folder: %w", err)
	}
	return filepath.Join(state, rest), nil
}

// job finds the job of these two builds, or makes it.
func (r *Request) job(ctx context.Context, h *Host) (*Job, error) {
	if err := r.builds(ctx, Exec(h.Program, h.Environ)); err != nil {
		return nil, err
	}
	return Open(r, h.Program)
}

// key is the job's name: the request, with the sums of its builds, and the program that plays it.
func (r *Request) key(home string) string {
	h := sha256.New()
	data, _ := json.Marshal(r)
	_, _ = h.Write(data)
	_, _ = h.Write([]byte(home))
	return hex.EncodeToString(h.Sum(nil))[:16]
}

// Job is a review's folder in the account's own state: what was asked, how far it is, and the answer.
type Job struct{ Dir string }

func (j *Job) file(name string) string { return filepath.Join(j.Dir, name) }

// Out is the folder with the answer: review.json, the pictures and the recordings.
func (j *Job) Out() string { return j.file("answer") }

func jobsFolder() (string, error) {
	state, err := run.StateDir()
	if err != nil {
		return "", fmt.Errorf("the account's state folder: %w", err)
	}
	return filepath.Join(state, "reviews"), nil
}

// Open finds the job of a request, or makes it.
func Open(r *Request, program string) (*Job, error) {
	base, err := jobsFolder()
	if err != nil {
		return nil, err
	}
	if made := os.MkdirAll(base, 0o700); made != nil {
		return nil, made
	}
	job := &Job{Dir: filepath.Join(base, r.key(program))}
	if _, err = os.Stat(job.file("request.json")); err == nil {
		return job, nil
	}
	clearOld(base)
	stage, err := os.MkdirTemp(base, ".new-")
	if err != nil {
		return nil, err
	}
	data, _ := json.MarshalIndent(r, "", " ")
	if err := os.WriteFile(filepath.Join(stage, "request.json"), data, 0o600); err != nil {
		return nil, err
	}
	if err := os.Rename(stage, job.Dir); err != nil { // another call made it meanwhile
		_ = os.RemoveAll(stage)
		if _, statErr := os.Stat(job.file("request.json")); statErr != nil {
			return nil, err
		}
		return job, nil
	}
	return job, nil
}

// clearOld removes the oldest finished jobs past keepJobs and keepSize, and those that ended without a word a day ago or more. One that
// runs is never touched.
func clearOld(base string) {
	entries, err := os.ReadDir(base)
	if err != nil {
		return
	}
	type old struct {
		at  time.Time
		dir string
	}
	var list []old
	for _, e := range entries {
		if e.Name() == slotsFolder {
			continue
		}
		dir := filepath.Join(base, e.Name())
		if info, err := os.Stat(filepath.Join(dir, "done")); err == nil {
			list = append(list, old{info.ModTime(), dir})
		} else if info, err := e.Info(); err == nil && time.Since(info.ModTime()) > 24*time.Hour { // no job runs that long
			_ = os.RemoveAll(dir)
		}
	}
	slices.SortFunc(list, func(a, b old) int { return b.at.Compare(a.at) })
	total := int64(0)
	for i, o := range list {
		total += sizeOf(o.dir)
		if i >= keepJobs || total > keepSize {
			_ = os.RemoveAll(o.dir)
		}
	}
}

func sizeOf(dir string) int64 {
	total := int64(0)
	_ = filepath.WalkDir(dir, func(_ string, e fs.DirEntry, err error) error {
		if err == nil && e.Type().IsRegular() {
			if info, err := e.Info(); err == nil {
				total += info.Size()
			}
		}
		return nil
	})
	return total
}

// state is where a job stands.
type state struct {
	Code    string `json:"code,omitempty"`
	Message string `json:"message,omitempty"`
	nextstep.Said
	Done bool `json:"done"`
	OK   bool `json:"ok"`
}

func (j *Job) state() (state, bool) {
	var s state
	data, err := os.ReadFile(j.file("done"))
	return s, err == nil && json.Unmarshal(data, &s) == nil
}

// finish writes how the job ended, in one step.
func (j *Job) finish(err error) {
	s := state{Done: true, OK: err == nil}
	if err != nil {
		s.Code, s.Message = "failed", err.Error()
		var wrong *usageError
		var failed *failedError
		switch {
		case errors.As(err, &wrong):
			s.Code, s.Said = "usage", wrong.next.Said("")
		case errors.As(err, &failed):
			s.Code, s.Said = pick(failed.code, "failed"), failed.next.Said("")
			if s.Code == "usage" { // a command this review wrote was refused: not the caller's mistake
				s.Code = "failed"
			}
		}
	}
	data, _ := json.Marshal(s)
	_ = os.WriteFile(j.file("done.part"), data, 0o600)
	_ = os.Rename(j.file("done.part"), j.file("done"))
}

func pick(a, b string) string {
	if a != "" {
		return a
	}
	return b
}

// Log is what the job says on its way, one line at a time.
func (j *Job) log(format string, args ...any) {
	f, err := os.OpenFile(j.file("log"), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o600)
	if err != nil {
		return
	}
	defer func() { _ = f.Close() }()
	_, _ = fmt.Fprintf(f, "%s %s\n", time.Now().UTC().Format("15:04:05"), fmt.Sprintf(format, args...))
}

// Play plays a job to its end. It is the job's own process: whoever asked may be gone.
func (j *Job) Play(ctx context.Context, front Front) {
	ctx, cancel := context.WithTimeout(ctx, jobLimit)
	defer cancel()
	data, err := os.ReadFile(j.file("request.json"))
	var r Request
	if err == nil {
		err = json.Unmarshal(data, &r)
	}
	if err == nil {
		err = j.play(ctx, front, &r)
	}
	if err != nil {
		j.log("stopped: %v", err)
	}
	j.finish(err)
}

// player plays one request. Both sides are played at the same time, each on a phone of its own; when there is no room for two, both take
// turns on one.
type player struct {
	began   time.Time
	job     *Job
	r       *Request
	proof   *review.Proof // when it is not that of a review's own plays
	shared  *phone        // the one phone, when there was no room for a second
	phones  [2]*phone     // before, after
	kit     review.Kit
	appsAre [2]App
	device  string
	rounds  []*review.Round
	kept    []keptTake
	unsure  []string
	sides   [2]review.Side // before, after
	size    [2]float64
	mu      sync.Mutex // guards what both sides write
}

type keptTake struct {
	data []byte
	row  review.Kept
	side int
}

func (j *Job) play(ctx context.Context, front Front, r *Request) error {
	p := &player{job: j, r: r, began: time.Now()}
	defer func() {
		for _, ph := range p.phones {
			if ph != nil {
				ph.stop(ctx)
				ph.slot.free()
			}
		}
	}()
	for side := range p.phones {
		slot, err := takeSlot(filepath.Join(filepath.Dir(j.Dir), slotsFolder))
		if err != nil {
			return err
		}
		p.phones[side] = &phone{front: front, name: slot.name, slot: slot, store: storeRoot, log: j.log}
	}
	if err := p.version(ctx, front); err != nil {
		return err
	}
	answer, err := p.play(ctx)
	if err != nil {
		return err
	}
	return p.write(answer)
}

// storeRoot is where this account's scripts keep their recordings.
func storeRoot() (string, error) {
	state, err := run.StateDir()
	if err != nil {
		return "", fmt.Errorf("the account's state folder: %w", err)
	}
	root, err := runverbs.ArtifactRoot(nil, state)
	if err != nil {
		return "", fmt.Errorf("the account's recordings: %w", err)
	}
	return root, nil
}

func (p *player) version(ctx context.Context, front Front) error {
	var v struct {
		Release *string `json:"release"`
		Version string  `json:"version"`
		Content string  `json:"kit_content"`
	}
	if err := ask(ctx, front, "Reading Frostline's version", &v, "", "version"); err != nil {
		return err
	}
	p.kit = review.Kit{Version: v.Version, Digest: review.Sum(v.Content)}
	if v.Release != nil {
		p.kit.Version = *v.Release
	}
	return nil
}

// phoneOf is the phone a side is played on now.
func (p *player) phoneOf(side int) *phone {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.shared != nil {
		return p.shared
	}
	return p.phones[side]
}

// share gives both sides the other side's phone, when it has one and this side got none. False: there is no other, so this one waits.
func (p *player) share(side int, own *phone) bool {
	p.mu.Lock()
	defer p.mu.Unlock()
	if other := p.phones[1-side]; p.shared == nil && own != other && other.held.Load() {
		p.shared = other
		p.job.log("There is no room for two phones: both versions take turns on one.")
		return true
	}
	return false
}

// attempt is one play of a side on its phone, on the app started fresh.
func (p *player) attempt(ctx context.Context, side, round int, how plan) (*played, error) {
	app := []string{p.r.Before, p.r.After}[side]
	at := side
	if how.other {
		at = 1 - side
	}
	ph := p.phoneOf(at)
	ph.turn.Lock()
	defer ph.turn.Unlock()
	s, err := ph.start(ctx, app, p.rounds[round].Name)
	var ends *endsAtStartError
	if errors.As(err, &ends) && side == 1 { // the old version starts, this one does not
		return endedAtStart(ends), nil
	}
	if err != nil {
		if noRoom(err) {
			ph.stop(ctx)
			if p.share(at, ph) {
				return nil, errShared
			}
		}
		return nil, err
	}
	if other := p.same(side, &s.App); other != nil {
		return nil, other
	}
	p.mu.Lock()
	p.device, p.size = s.Type.Name, s.Type.Points
	p.mu.Unlock()
	out, err := ph.play(ctx, &p.r.Steps, s.Type.Points, how)
	var lost *lostError
	if errors.As(err, &lost) {
		ph.stop(ctx)
	}
	return out, err
}

// errShared: this side plays again at once, on the other side's phone.
var errShared = errors.New("both versions take turns on one phone")

// once is one play of a side in a round. It waits when others hold the room, and plays again when a phone ends under it.
func (p *player) once(ctx context.Context, side, round int, how plan) (*played, error) {
	var out *played
	var last error
	waited, losses := false, 0
	bounded, cancel := context.WithTimeout(ctx, roomWait)
	defer cancel()
	err := sampler.Until(bounded, sampler.Retry, roomRetry, func(context.Context) (bool, error) {
		for {
			out, last = p.attempt(ctx, side, round, how)
			var lost *lostError
			switch {
			case last == nil:
				return true, nil
			case errors.Is(last, errShared):
				continue
			case errors.As(last, &lost) && losses < maxLosses:
				losses++
				p.job.log("%v. Playing them again on a new one.", last)
				continue
			case !noRoom(last):
				return false, last
			case !waited:
				p.job.log("Frostline has no room for a recording right now. Waiting.")
				waited = true
			}
			return false, nil
		}
	})
	if err != nil {
		if last != nil {
			return nil, last
		}
		return nil, err
	}
	if out == nil {
		return nil, errors.New("a play without an answer")
	}
	p.keep(side, round, out)
	return out, nil
}

// both does one thing for each side at the same time. The first that fails ends the other.
func (p *player) both(ctx context.Context, do func(ctx context.Context, side int) error) error {
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	var wg sync.WaitGroup
	var failed [2]error
	for side := range 2 {
		wg.Go(func() {
			if failed[side] = do(ctx, side); failed[side] != nil {
				cancel()
			}
		})
	}
	wg.Wait()
	for _, err := range failed { // the reason, not what it ended
		if err != nil && !errors.Is(err, context.Canceled) {
			return err
		}
	}
	return errors.Join(failed[0], failed[1])
}

// same is whether the phone runs the build this side is about. A review of the wrong build is worse than none.
func (p *player) same(side int, app *App) error {
	if app.Sum == "" {
		return &failedError{doing: "Reading the phone", message: "it does not say which build it runs"}
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	have := &p.appsAre[side]
	if have.Sum == "" {
		*have = *app
		p.sides[side] = review.Side{App: "sha256:" + app.Sum, BundleID: app.Bundle, Named: filepath.Base(strings.TrimSuffix([]string{p.r.Before, p.r.After}[side], "/")), Kept: []review.Kept{}}
		if app.Files != "" {
			p.sides[side].Files = review.Sum("sha256:" + app.Files)
		}
		return nil
	}
	if have.Sum != app.Sum {
		return &failedError{doing: "Reading the phone", message: "the build changed while it was looked at: play it again when it is finished"}
	}
	return nil
}

func (p *player) keep(side, round int, out *played) {
	p.mu.Lock()
	defer p.mu.Unlock()
	n := p.sides[side].Plays
	p.sides[side].Plays++
	list := &p.rounds[round].Before
	if side == 1 {
		list = &p.rounds[round].After
	}
	out.Kept = len(out.kept)
	*list = append(*list, out.Played)
	for i := range out.kept {
		p.kept = append(p.kept, keptTake{side: side, data: out.files[i], row: review.Kept{ID: out.kept[i], SHA256: out.sums[i], Round: round, Play: n, Take: i, Stepped: i > 0 && i <= len(out.Inputs) && out.SteppedAt(i-1)}})
		out.Takes[i].ID = out.kept[i]
	}
	p.job.log("%s, %s: %d inputs%s%s", []string{"before", "after"}[side], pick(p.rounds[round].Name, "as it comes"), len(out.Inputs), byFrame(out),
		map[bool]string{true: ", stopped at " + stepOf(out.Stopped), false: ""}[out.Stopped != nil])
}

// byFrame says how many inputs of a play went frame by frame.
func byFrame(out *played) string {
	n := 0
	for i := range out.Inputs {
		if out.Inputs[i].Verb == "tap" && out.SteppedAt(i) {
			n++
		}
	}
	if n == 0 {
		return ""
	}
	return fmt.Sprintf(", %d of them frame by frame", n)
}

func stepOf(s *review.Stop) string {
	if s == nil {
		return ""
	}
	return s.Step
}

// again is one more play of a side that already got to the end. When it does not, the answer says that it was not looked at twice.
func (p *player) again(ctx context.Context, side, round int, how plan) error {
	_, err := p.once(ctx, side, round, how)
	var failed *failedError
	if errors.As(err, &failed) && !noRoom(err) && ctx.Err() == nil {
		p.mu.Lock()
		defer p.mu.Unlock()
		said := []string{"The old", "The new"}[side] + " version could not be played once more, so a difference here may be one that comes and goes."
		if !slices.Contains(p.unsure, said) {
			p.unsure = append(p.unsure, said)
		}
		p.job.log("%s (%v)", said, err)
		return nil
	}
	return err
}

// play plays both sides until every difference was seen twice, and sorts them.
func (p *player) play(ctx context.Context) (*review.Answer, error) {
	p.rounds = []*review.Round{{}}
	for _, name := range p.r.Rounds {
		p.rounds = append(p.rounds, &review.Round{Name: name})
	}
	var first [2]*played
	if err := p.both(ctx, func(ctx context.Context, side int) (err error) {
		first[side], err = p.once(ctx, side, 0, plan{})
		return err
	}); err != nil {
		return nil, err
	}
	// Frame by frame a tap goes to the place it went to on this side before. Only a side that got to the end is played that way, and only the
	// taps whose movement the first plays do not settle: a tap takes 5 to 20 times as long.
	unsettled, all := review.Unsettled(first[0].Played, first[1].Played)
	stepped := func(side int, only string) plan {
		if p.r.Still || first[side].Stopped != nil || !hasPoint(first[side].points) {
			return plan{}
		}
		return planFor(first[side], only)
	}
	second := func(side int) plan {
		if all {
			return stepped(side, "")
		}
		if how := stepped(side, unsettled); unsettled != "" && hasPoint(how.points) {
			return plan{points: how.points} // to the end of the steps: it is the second play of everything else
		}
		return plan{}
	}
	quiet, err := p.quiet(first)
	if err != nil {
		return nil, err
	}
	if !quiet {
		if err := p.both(ctx, func(ctx context.Context, side int) error { return p.again(ctx, side, 0, second(side)) }); err != nil {
			return nil, err
		}
	}
	for n := 1; n < len(p.rounds); n++ {
		if err := p.both(ctx, func(ctx context.Context, side int) error { _, err := p.once(ctx, side, n, plan{}); return err }); err != nil {
			return nil, err
		}
	}
	if p.r.Times > 0 {
		if err := p.times(ctx, p.r.Times); err != nil {
			return nil, err
		}
	}
	late, held := 0, false
	for asked := map[review.Want]bool{}; ; {
		answer, wants, err := review.Judge(p.r.Meant, p.rounds)
		if err != nil {
			return nil, fmt.Errorf("sort the differences: %w", err)
		}
		wants = slices.DeleteFunc(wants, func(w review.Want) bool { return asked[w] })
		if len(wants) == 0 && (held || answer.Stopped == nil && answer.Count(review.Surprise) == 0) {
			return answer, nil
		}
		if len(wants) == 0 { // what the old version does by itself now and then can come twice on the new one by chance
			held = true
			p.job.log("something unexpected shows: the old version twice more, to see whether it does that by itself")
			err = p.both(ctx, func(ctx context.Context, side int) error { return p.again(ctx, 0, 0, plan{other: side == 1}) })
			if err != nil {
				return nil, err
			}
			continue
		}
		for _, w := range wants {
			asked[w] = true
			switch {
			case w.Times && time.Since(p.began) > lateBudget:
				if !slices.Contains(p.unsure, notTimed) {
					p.unsure = append(p.unsure, notTimed)
				}
			case w.Times: // one more play of each at a time, for as long as it still seems so: mostly the first late play was chance
				if late++; late == 1 {
					p.job.log("a tap seems to take longer: both versions once more, up to %d times", timePlays)
				}
				err = p.both(ctx, func(ctx context.Context, side int) error {
					return p.again(ctx, side, 0, plan{short: true, until: lastOf(w.Inputs)})
				})
				asked[w] = late >= timePlays
			case w.Inputs != "":
				p.job.log("a movement seems to differ: looking at it once more on both versions")
				err = p.both(ctx, func(ctx context.Context, side int) error { return p.again(ctx, side, w.Round, stepped(side, w.Inputs)) })
			default:
				p.job.log("a difference has to show again: both versions once more")
				err = p.both(ctx, func(ctx context.Context, side int) error { return p.again(ctx, side, w.Round, plan{}) })
			}
			if err != nil {
				return nil, err
			}
		}
	}
}

// quiet is whether the second plays can be left out. Without the movement they are there to see a difference once more: when the first ones got to
// the end and nothing at all differs, not even something that only moved or seems to take longer, the time is better spent on another flow.
func (p *player) quiet(first [2]*played) (bool, error) {
	if !p.r.Still || first[0].Stopped != nil || first[1].Stopped != nil {
		return false, nil
	}
	a, wants, err := review.Judge(p.r.Meant, p.rounds[:1])
	if err != nil {
		return false, fmt.Errorf("sort the differences: %w", err)
	}
	return len(a.Differences) == 0 && len(wants) == 0 && len(a.Unsure) == 0, nil
}

// planFor is a play frame by frame: at every tap, or only at the inputs a list names. The taps are counted by themselves, the inputs
// with everything else the steps do.
func planFor(first *played, only string) plan {
	if only == "" {
		return plan{points: first.points}
	}
	out := plan{points: make([]point, len(first.points)), short: true, until: lastOf(only)}
	names, tap := strings.Fields(only), 0
	for i, in := range first.Inputs {
		if in.Verb != "tap" {
			continue
		}
		if tap < len(first.points) && slices.Contains(names, strconv.Itoa(i)) {
			out.points[tap] = first.points[tap]
		}
		tap++
	}
	return out
}

// lastOf is the last input a list names.
func lastOf(only string) int {
	last := 0
	for _, word := range strings.Fields(only) {
		n, _ := strconv.Atoi(word)
		last = max(last, n)
	}
	return last
}

// times plays both sides in turn until each has n normal plays, so that a busy minute falls on both.
func (p *player) times(ctx context.Context, n int) error {
	normal := func(list []*review.Played) int {
		count := 0
		for _, q := range list {
			if !q.Stepped {
				count++
			}
		}
		return count
	}
	for range n {
		for side, list := range []*[]*review.Played{&p.rounds[0].Before, &p.rounds[0].After} {
			if normal(*list) < n {
				if err := p.again(ctx, side, 0, plan{}); err != nil {
					return err
				}
			}
		}
	}
	return nil
}

// write writes the answer's folder and puts it in its place in one step.
func (p *player) write(a *review.Answer) error {
	a.Name, a.Created, a.Device, a.Kit = p.r.Name, p.began.UTC().Format(time.RFC3339), p.device, p.kit
	a.Steps = review.Steps{File: p.r.File, SHA256: review.Sum("sha256:" + p.r.SHA256), Count: p.r.Steps.Count}
	a.Unsure = append(a.Unsure, p.unsure...)
	a.Proof = review.Proof{Level: "kept", Says: "The recordings lie beside this answer, with their sums. This account could have changed them."}
	if p.proof != nil {
		a.Proof = *p.proof
	}
	a.Finish()
	pictures := a.Pictures(review.Main(p.rounds[0].Before), review.Main(p.rounds[0].After))
	stage := p.job.file("answer.part")
	if err := os.RemoveAll(stage); err != nil {
		return err
	}
	for _, dir := range []string{"pictures", "takes"} {
		if err := os.MkdirAll(filepath.Join(stage, dir), 0o700); err != nil {
			return err
		}
	}
	for name, png := range pictures {
		if err := os.WriteFile(filepath.Join(stage, name), png, 0o600); err != nil {
			return err
		}
	}
	for _, k := range p.kept {
		k.row.File = fmt.Sprintf("takes/%s%d-%d.tar", []string{"b", "a"}[k.side], k.row.Play, k.row.Take)
		if err := os.WriteFile(filepath.Join(stage, k.row.File), k.data, 0o600); err != nil {
			return err
		}
		p.sides[k.side].Kept = append(p.sides[k.side].Kept, k.row)
	}
	plays, err := json.Marshal(p.rounds)
	if err != nil {
		return fmt.Errorf("write the plays: %w", err)
	}
	plays = append(plays, '\n')
	if wrote := os.WriteFile(filepath.Join(stage, filepath.FromSlash(playsFile)), plays, 0o600); wrote != nil {
		return wrote
	}
	a.Before, a.After, a.Plays = p.sides[0], p.sides[1], review.SumOf(plays)
	data, err := json.MarshalIndent(a, "", " ")
	if err != nil {
		return fmt.Errorf("write the answer: %w", err)
	}
	if err := os.WriteFile(filepath.Join(stage, "review.json"), append(data, '\n'), 0o600); err != nil {
		return err
	}
	if err := os.RemoveAll(p.job.Out()); err != nil {
		return err
	}
	return os.Rename(stage, p.job.Out())
}
