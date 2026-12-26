//go:build linux

package reviewflow

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"io/fs"
	"math"
	"os"
	"path/filepath"
	"slices"
	"strings"

	"frostline/review"
)

// playsFile holds what each play did, beside its recordings.
const playsFile = "takes/plays.json"

// Checked is what `frostline review --check` found.
type Checked struct {
	Cmd        string   `json:"cmd"`
	Folder     string   `json:"folder"`
	Says       string   `json:"says"`
	Wrong      []string `json:"wrong"` // what does not hold, a sentence each
	Recordings int      `json:"recordings"`
	OK         bool     `json:"ok"`
}

// check makes an answer again from the recordings it was read from, and says whether it is the same one. builds may name the two builds
// too: then their files have to be those the phones ran. It needs no phone, so anybody who got the folder can do it.
func check(folder string, builds []string) (*Checked, error) {
	a, err := Read(folder)
	if err != nil {
		return nil, err
	}
	if a.Plays == "" {
		return nil, usage("this answer does not say what its plays did, so it cannot be made again: another version of Frostline made it")
	}
	out := &Checked{Cmd: "review", Folder: folder, Wrong: []string{}, Recordings: len(a.Before.Kept) + len(a.After.Kept)}
	wrong := func(format string, args ...any) { out.Wrong = append(out.Wrong, fmt.Sprintf(format, args...)) }
	rounds, err := playsOf(folder, a, wrong)
	if err != nil {
		return nil, err
	}
	if len(out.Wrong) == 0 {
		if err := sameAnswer(folder, a, rounds, wrong); err != nil {
			return nil, err
		}
	}
	holds := len(out.Wrong) == 0
	for i, path := range builds {
		side := []*review.Side{&a.Before, &a.After}[i]
		sum, err := filesSum(path)
		switch {
		case err != nil:
			return nil, usage("read %s: %v", path, err)
		case side.Files == "":
			wrong("The answer does not say which files %s had: the Frostline that played it was too old for that.", side.Named)
		case side.Files != sum:
			wrong("%s is not the build that was played: its files have the sum %s, and those of the answer %s.", filepath.Base(path), short(string(sum)), short(string(side.Files)))
		}
	}
	out.OK = len(out.Wrong) == 0
	switch {
	case !out.OK && holds && a.Before.Files == "":
		out.Says = "Its recordings give the same answer again. Whether they come from these two builds is not known."
	case !out.OK:
		out.Says = "This answer does not hold."
	case len(builds) > 0:
		out.Says = fmt.Sprintf("It holds: its %d recordings are the ones it was made from, they give the same answer again, and these are the two builds.", out.Recordings)
	default:
		out.Says = fmt.Sprintf("It holds: its %d recordings are the ones it was made from, and they give the same answer again.", out.Recordings)
	}
	return out, nil
}

// playsOf reads the plays of an answer back from its folder, each with its recordings.
func playsOf(folder string, a *review.Answer, wrong func(string, ...any)) ([]*review.Round, error) {
	data, err := os.ReadFile(filepath.Join(folder, filepath.FromSlash(playsFile))) // #nosec G304 -- the folder that was named
	if err != nil {
		return nil, fmt.Errorf("the recordings do not lie beside this answer: %w", err)
	}
	if review.SumOf(data) != a.Plays {
		wrong("%s is not the file this answer was made from.", playsFile)
	}
	var rounds []*review.Round
	if err := json.Unmarshal(data, &rounds); err != nil {
		return nil, fmt.Errorf("read %s: %w", playsFile, err)
	}
	for side, kept := range [][]review.Kept{a.Before.Kept, a.After.Kept} {
		for n, r := range rounds {
			if r == nil {
				return nil, fmt.Errorf("%s has an empty round", playsFile)
			}
			plays := [][]*review.Played{r.Before, r.After}[side]
			if err := fill(folder, slices.DeleteFunc(slices.Clone(plays), func(p *review.Played) bool { return p == nil || p.Kept == 0 }), kept, n, wrong); err != nil {
				return nil, err
			}
		}
	}
	return rounds, nil
}

// fill gives the plays of one side and round their recordings. The plays are in the order they were made, and so are their numbers.
func fill(folder string, plays []*review.Played, kept []review.Kept, round int, wrong func(string, ...any)) error {
	var numbers []int
	for i := range kept {
		if kept[i].Round == round && !slices.Contains(numbers, kept[i].Play) {
			numbers = append(numbers, kept[i].Play)
		}
	}
	slices.Sort(numbers)
	if len(numbers) != len(plays) {
		wrong("There are recordings of %d plays, and %d plays.", len(numbers), len(plays))
		return nil
	}
	for i := range kept {
		k := &kept[i]
		if k.Round != round {
			continue
		}
		if !filepath.IsLocal(filepath.FromSlash(k.File)) {
			return fmt.Errorf("the answer names a recording outside of its folder: %q", k.File)
		}
		data, err := os.ReadFile(filepath.Join(folder, filepath.FromSlash(k.File))) // #nosec G304 -- inside the folder that was named
		if err != nil {
			wrong("The recording %s is missing.", k.File)
			continue
		}
		if review.SumOf(data) != k.SHA256 {
			wrong("The recording %s is not the one this answer was made from.", k.File)
		}
		take, err := review.ReadTake(bytes.NewReader(data))
		if err != nil {
			wrong("The recording %s cannot be read: %v", k.File, err)
			continue
		}
		take.ID = k.ID
		play := plays[slices.Index(numbers, k.Play)]
		play.Takes = append(play.Takes, take)
	}
	return nil
}

// sameMovements looks at the pictures that whoever shows a movement put beside the answer (review/pr/frames.py): they have to be the ones of its
// recording, all of them, each at its time. An answer as Frostline wrote it has none.
func sameMovements(folder string, a, b *review.Answer, rounds []*review.Round, wrong func(string, ...any)) error {
	takes := map[review.TakeID]*review.Take{}
	for _, r := range rounds {
		for _, p := range slices.Concat(r.Before, r.After) {
			for _, t := range p.Takes {
				takes[t.ID] = t
			}
		}
	}
	for i := range min(len(a.Motions), len(b.Motions)) {
		for n, was := range []*review.MotionSide{a.Motions[i].Before, a.Motions[i].After} {
			is := []*review.MotionSide{b.Motions[i].Before, b.Motions[i].After}[n]
			if was == nil || is == nil || len(was.Frames) == 0 {
				continue
			}
			var moments []review.Moment
			if t := takes[is.Recording]; t != nil {
				moments = t.Between(is.Starts, is.Ends)
			}
			if len(moments) != len(was.Frames) {
				wrong("A movement shows %d pictures, and its recording has %d.", len(was.Frames), len(moments))
			}
			for k, f := range was.Frames {
				if !filepath.IsLocal(filepath.FromSlash(f.File)) {
					return fmt.Errorf("the answer names a picture outside of its folder: %q", f.File)
				}
				have, missing := os.ReadFile(filepath.Join(folder, filepath.FromSlash(f.File))) // #nosec G304 -- inside the folder that was named
				if k < len(moments) && (missing != nil || !bytes.Equal(have, moments[k].PNG) || math.Abs(f.MS-moments[k].MS) > 0.06) {
					wrong("The picture %s of a movement is not the one its recording has at %.1f ms.", f.File, moments[k].MS)
				}
			}
			is.Frames = was.Frames
		}
	}
	return nil
}

// sameAnswer sorts the recordings again and compares what comes out, the pictures too.
func sameAnswer(folder string, a *review.Answer, rounds []*review.Round, wrong func(string, ...any)) error {
	if len(rounds) == 0 {
		wrong("%s has no plays.", playsFile)
		return nil
	}
	b, _, err := review.Judge(orNone(a.Meant), rounds)
	if err != nil {
		return fmt.Errorf("sort the recordings: %w", err)
	}
	b.Finish()
	for name, png := range b.Pictures(review.Main(rounds[0].Before), review.Main(rounds[0].After)) {
		have, missing := os.ReadFile(filepath.Join(folder, filepath.FromSlash(name))) // #nosec G304 -- a name this program made
		if missing != nil || !bytes.Equal(have, png) {
			wrong("The picture %s is not the one in the recordings.", name)
		}
	}
	if outside := sameMovements(folder, a, b, rounds, wrong); outside != nil {
		return outside
	}
	// What no recording says is taken over: who played it, where and when.
	b.Name, b.Created, b.Device, b.Kit, b.Proof, b.Steps, b.Plays, b.Before, b.After, b.Log = a.Name, a.Created, a.Device, a.Kit, a.Proof, a.Steps, a.Plays, a.Before, a.After, a.Log
	for _, said := range b.Unsure { // what the plays themselves add to it no recording says
		if !slices.Contains(a.Unsure, said) {
			wrong("The answer leaves out what its recordings say: %s", said)
		}
	}
	b.Unsure = a.Unsure
	was, err := json.Marshal(a)
	if err != nil {
		return fmt.Errorf("compare the answers: %w", err)
	}
	is, err := json.Marshal(b)
	if err != nil {
		return fmt.Errorf("compare the answers: %w", err)
	}
	if !bytes.Equal(was, is) {
		wrong("The recordings say something else than this answer: %s against %s. A newer Frostline may sort them in another way.", counted(b), counted(a))
	}
	return nil
}

func counted(a *review.Answer) string {
	return fmt.Sprintf("%d surprises, %d asked for, %d only moved", a.Count(review.Surprise), a.Count(review.Asked), a.Count(review.OnlyMoved))
}

// filesSum is the sum over a build's files, as `up` says it (content_signature in stack/tools/frostline_appstage.py):
//
//	cd My.app && find . -type f ! -name '._*' ! -name .DS_Store -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum
func filesSum(app string) (review.Sum, error) {
	var names []string
	err := filepath.WalkDir(app, func(path string, e fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if e.Type().IsRegular() && !strings.HasPrefix(e.Name(), "._") && e.Name() != ".DS_Store" {
			names = append(names, "./"+filepath.ToSlash(strings.TrimPrefix(path, strings.TrimSuffix(app, "/")+"/")))
		}
		return nil
	})
	if err != nil {
		return "", fmt.Errorf("list the build's files: %w", err)
	}
	slices.Sort(names)
	whole := sha256.New()
	for _, name := range names {
		sum, err := fileSum(filepath.Join(app, name))
		if err != nil {
			return "", err
		}
		mark := ""
		if strings.ContainsAny(name, "\\\n") { // as sha256sum writes such a name
			mark, name = "\\", strings.NewReplacer("\\", "\\\\", "\n", "\\n").Replace(name)
		}
		_, _ = fmt.Fprintf(whole, "%s%s  %s\n", mark, sum, name)
	}
	return review.Sum("sha256:" + hex.EncodeToString(whole.Sum(nil))), nil
}

func fileSum(path string) (string, error) {
	f, err := os.Open(path) // #nosec G304 -- a file of the build that was named
	if err != nil {
		return "", fmt.Errorf("read the build: %w", err)
	}
	defer func() { _ = f.Close() }()
	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		return "", fmt.Errorf("read the build: %w", err)
	}
	return hex.EncodeToString(h.Sum(nil)), nil
}
