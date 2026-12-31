package workspace

import (
	"encoding/json"
	"math/rand/v2"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"
)

// madeUp makes mount tables out of pieces that lie over, on, beside and below the private root's two places.
type madeUp struct {
	*rand.Rand

	places []string
}

func (m madeUp) pick(first string, others ...string) string {
	if at := m.IntN(len(others) + 1); at < len(others) {
		return others[at]
	}
	return first
}

// point is a mount point as the kernel writes one, or nearly.
func (m madeUp) point() string {
	at := m.places[m.IntN(len(m.places))]
	switch m.IntN(14) {
	case 0, 1, 2:
	case 3, 4, 5, 6: // a folder above it
		for range 1 + m.IntN(6) {
			at = filepath.Dir(at)
		}
	case 7:
		at += m.pick("/below", "/below/it")
	case 8:
		at += m.pick("2", "-old", "\u00e9") // begins the same
	case 9:
		at = strings.TrimSuffix(filepath.Dir(at), "e") // the start of a folder's name
	case 10:
		at = m.pick("//", at+"/", filepath.Dir(at)+"/", "/"+at, "/..", at+"/..", filepath.Dir(at)+"/../core-io", ".")
	case 11:
		at += m.pick("//deleted", "\\040(deleted)")
	case 12:
		return m.pick("/mnt/a\\040b", "/mnt/a\\134b", "/mnt/\\043", "/mnt/a\rb", "/mnt/a\u00a0b", "/mnt/a\x1cb", at+"\u00a0x", "/\u2003")
	default:
		return m.pick("/proc", "/tmp", "/home", "/var/lib/other")
	}
	return mountinfoEscape.Replace(at)
}

func (m madeUp) row() string {
	id, parent, point := strconv.Itoa(20+m.IntN(30)), strconv.Itoa(20+m.IntN(30)), m.point()
	root := m.pick("/", "/", "/", m.places[0], m.places[1], "/home/u", "/a\\040b") // the private folder shown at another path, too
	flags := m.pick("ro,nosuid,nodev,noexec", "ro,nosuid,nodev,noexec,relatime", "rw", "ro,nosuid,nodev")
	tail := m.pick("tmpfs frostline-nsguard ro", "tmpfs frostline-nsguard ro", "tmpfs tmpfs rw", "ext4 /dev/root rw", "overlay  rw", "fuse.x /a\\040b rw")
	optional := m.pick("", "", "shared:3 ", "master:4 shared:9 ")
	switch m.IntN(60) {
	case 0:
		return strings.Join([]string{id, parent, "0:9", root, point}, " ") // too few fields
	case 1:
		return " " + strings.Join([]string{id, parent, "0:9", root, point, flags, "-", tail}, "  ")
	case 2:
		return ""
	}
	return strings.Join([]string{id, parent, "0:9", root, point, flags, optional + "-", tail}, " ")
}

// table is a table like a device's, with the masks as they should be about half the time, and a few rows that are made up.
func (m madeUp) table() string {
	var rows []string
	guard := " ro,nosuid,nodev,noexec - tmpfs frostline-nsguard ro"
	if m.IntN(8) != 0 {
		rows = append(rows, "10 1 0:1 / / rw - overlay overlay rw", "11 10 8:1 /home/u/state "+mountinfoEscape.Replace(filepath.Dir(m.places[0]))+" rw - ext4 /dev/root rw",
			"12 11 0:2 / "+mountinfoEscape.Replace(m.places[0])+guard, "13 10 0:3 / "+mountinfoEscape.Replace(m.places[1])+guard)
	}
	for range m.IntN(4) {
		rows = append(rows, m.row())
	}
	for range m.IntN(30) { // rows that say nothing of the private root
		rows = append(rows, "90 10 8:1 /home/u/state/dn-1 /var/lib/frostline/dn-"+strconv.Itoa(m.IntN(99))+" rw - ext4 /dev/root rw")
	}
	if m.IntN(10) == 0 && len(rows) > 4 {
		at := m.IntN(4)
		rows = append(rows[:at], rows[at+1:]...) // one of the four is missing
	}
	m.Shuffle(len(rows), func(i, j int) { rows[i], rows[j] = rows[j], rows[i] })
	if len(rows) == 0 {
		return ""
	}
	return strings.Join(rows, "\n") + "\n"
}

// The namespace service sends only the rows of a hidden thread's mount table that lie over the private root (frostline_nsd.rows_over),
// and the core judges those: on any table that must be its judgement of the whole. The tables are made up from a seed, cut by the
// service's own function and judged both ways.
func TestTheRowsTheServiceSendsAreJudgedAsTheWholeTable(t *testing.T) {
	t.Parallel()
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("no python3 here")
	}
	tools, err := filepath.Abs("../../../stack/tools")
	must(t, err)
	seed := uint64(time.Now().UnixNano()) //nolint:gosec // any number
	t.Logf("seed %d", seed)
	const each = 5000
	type asked struct {
		launcher launcherRecord
		Over     []string `json:"over"`
		Tables   []string `json:"tables"`
	}
	var in []asked
	for i, state := range [][2]string{
		{"/var/lib/frostline", "/home/u/.local/state/frostline"},
		{"/var/lib/frostline", "/home/a b/st\\ate\u00e9"},
		{"/home/u/state", "/home/u/state/inner"}, // one place lies over the other's folder
	} {
		m := madeUp{Rand: rand.New(rand.NewPCG(seed, uint64(i))), places: []string{state[0] + "/core-io", state[1] + "/core-io"}} //nolint:gosec // made-up tables
		launcher := launcherRecord{RealState: state[1]}
		q := asked{Over: launcher.places(m.places[0]), launcher: launcher}
		for range each {
			q.Tables = append(q.Tables, m.table())
		}
		in = append(in, q)
	}
	body, err := json.Marshal(in)
	must(t, err)
	const program = "import json, sys; sys.path.insert(0, sys.argv[1]); import frostline_nsd as N\n" +
		"print(json.dumps([[N.rows_over(t, N.points_over(q['over'])) for t in q['tables']] for q in json.load(sys.stdin)]))"
	cmd := exec.CommandContext(t.Context(), python, "-B", "-c", program, tools) //nolint:gosec // the test's own words
	cmd.Stdin = strings.NewReader(string(body))
	out, err := cmd.Output()
	must(t, err)
	var sent [][]string
	must(t, json.Unmarshal(out, &sent))
	if len(sent) != len(in) {
		t.Fatalf("%d lots of tables cut to %d", len(in), len(sent))
	}
	masked, unmasked, left := 0, 0, 0
	for i, cut := range sent {
		q := in[i]
		if len(cut) != len(q.Tables) {
			t.Fatalf("%d tables cut to %d", len(q.Tables), len(cut))
		}
		for j, rows := range cut {
			whole := q.Tables[j]
			want := q.launcher.masks([]byte(whole), q.Over[0])
			if got := q.launcher.masks([]byte(rows), q.Over[0]); got != want {
				t.Fatalf("seed %d: masked=%t on the rows sent, %t on the whole table\nwhole:\n%s\nsent:\n%s", seed, got, want, whole, rows)
			}
			if want {
				masked++
			} else {
				unmasked++
			}
			left += strings.Count(whole, "\n") - strings.Count(rows, "\n")
		}
	}
	t.Logf("%d tables masked, %d not, %d rows left out", masked, unmasked, left)
	if masked < each/2 || unmasked < each/2 || left < each {
		t.Fatalf("the tables prove little: %d masked, %d not, %d rows left out", masked, unmasked, left)
	}
}
