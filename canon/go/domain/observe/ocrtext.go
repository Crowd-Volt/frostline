package observe

import (
	"errors"
	"math"
	"slices"
	"sort"
	"strconv"
	"strings"
	"unicode"
)

// Python's OCR text rules (tools/frostline_ocr.py): the Tesseract passes and their arguments, the words of each pass's TSV, the
// merge of the passes' words into lines, and find, the rule that says whether a label is among them. ocr_oracle.json holds
// Python's own outputs for each.

// ocrMinConf is the confidence under which a word needs three letters or digits in a row to count.
const ocrMinConf = 30.0

// ocrFuzzy is the least ratio of a fuzzy match.
const ocrFuzzy = 0.8

// OCRPSMs are Tesseract's page segmentations each image is read with: 3 (automatic layout), then 11 (sparse text).
func OCRPSMs() []int { return []int{3, 11} }

// TesseractArgs are the arguments after the program of one pass over the PGM file at image (Python's _tsv).
func TesseractArgs(image string, psm int) []string {
	return []string{image, "stdout", "--psm", strconv.Itoa(psm), "--oem", "1", "-l", "eng", "--dpi", strconv.Itoa(72 * OCRScale), "tsv"}
}

// OCRPass is what one Tesseract pass printed, and its tag: the image's tag and the page segmentation ("g3", "c11").
type OCRPass struct {
	Tag string
	TSV string
}

// OCRWord is one word a pass read, its box in screen points.
type OCRWord struct {
	Text string
	Pass string
	Box  [4]float64
	Conf float64
}

// OCRLine is a line of words; Box and Conf are rounded to a tenth, as Python reports them.
type OCRLine struct {
	Text  string
	Words []OCRWord
	Box   [4]float64
	Conf  float64
}

// OCRMatch is one place a target was found: its words' text, the lowest confidence, the box and its centre, and how it matched
// (exact, exact-joined, contains, fuzzy; a fuzzy match has its ratio).
type OCRMatch struct {
	Text  string
	How   string
	Box   [4]float64
	C     [2]float64
	Conf  float64
	Ratio float64
}

// errOCRTSV is a TSV row whose box is not whole numbers: Tesseract never writes one, and Python stops on it.
var errOCRTSV = errors.New("tesseract tsv: a box that is not a number") //nolint:gochecknoglobals // a sentinel

// ocrWords are the word rows (level 5) of one pass's TSV with text and a confidence of zero or more (Python's _words).
func ocrWords(tsv string, tag string) ([]OCRWord, error) {
	var out []OCRWord
	lines := pySplitLines(tsv)
	for _, line := range lines[min(1, len(lines)):] {
		f := strings.Split(line, "\t")
		if len(f) < 12 || f[0] != "5" {
			continue
		}
		text := strings.TrimFunc(f[11], isPySpace)
		conf, err := strconv.ParseFloat(strings.TrimFunc(f[10], isPySpace), 64)
		if err != nil || text == "" || conf < 0 {
			continue
		}
		var box [4]float64
		for i := range 4 {
			v, err := strconv.Atoi(strings.TrimFunc(f[6+i], isPySpace))
			if err != nil {
				return nil, errOCRTSV
			}
			box[i] = float64(v) / OCRScale
		}
		out = append(out, OCRWord{Text: text, Conf: conf, Box: box, Pass: tag})
	}
	return out, nil
}

// pySplitLines is str.splitlines: the line ends are \n, \r\n, \r, \v, \f, \x1c-\x1e, \x85, U+2028 and U+2029.
func pySplitLines(s string) []string {
	out := []string{}
	start := 0
	runes := []rune(s)
	for i := 0; i < len(runes); i++ {
		switch runes[i] {
		case '\n', '\r', '\v', '\f', 0x1c, 0x1d, 0x1e, 0x85, 0x2028, 0x2029:
			out = append(out, string(runes[start:i]))
			if runes[i] == '\r' && i+1 < len(runes) && runes[i+1] == '\n' {
				i++
			}
			start = i + 1
		}
	}
	if start < len(runes) {
		out = append(out, string(runes[start:]))
	}
	return out
}

// OCRLines merges the passes' words (in pass order: a word whose box overlaps an earlier one by 60% of the smaller is the same
// reading of one word, or noise, and the higher confidence wins) and groups them into lines, top to bottom (Python's read).
func OCRLines(passes []OCRPass) ([]OCRLine, error) {
	words := make([]OCRWord, 0, 64)
	for _, pass := range passes {
		got, err := ocrWords(pass.TSV, pass.Tag)
		if err != nil {
			return nil, err
		}
		for _, wd := range got {
			if !strings.ContainsFunc(wd.Text, isPyWord) || (wd.Conf < ocrMinConf && !hasASCIIAlnumRun(wd.Text, 3)) {
				continue // punctuation-only noise (textures, icons) would split lines
			}
			dup := -1
			for i := range words {
				o := &words[i]
				if ocrOverlap(o.Box, wd.Box) > 0.6 && (ocrSameWord(o.Text, wd.Text) || min(o.Conf, wd.Conf) < 0.8*max(o.Conf, wd.Conf)) {
					dup = i
					break
				}
			}
			switch {
			case dup < 0:
				words = append(words, wd)
			case wd.Conf > words[dup].Conf:
				words[dup] = wd
			}
		}
	}
	var out []OCRLine
	for _, ws := range ocrGroup(words) {
		x0, y0, x1, y1 := spanBox(ws)
		texts := make([]string, len(ws))
		conf := math.Inf(1)
		for i := range ws {
			texts[i] = ws[i].Text
			conf = min(conf, ws[i].Conf)
		}
		out = append(out, OCRLine{Text: strings.Join(texts, " "), Conf: pyRound1(conf), Words: ws,
			Box: [4]float64{pyRound1(x0), pyRound1(y0), pyRound1(x1 - x0), pyRound1(y1 - y0)}})
	}
	sort.SliceStable(out, func(i, j int) bool {
		ri, rj := math.RoundToEven(out[i].Box[1]/6), math.RoundToEven(out[j].Box[1]/6)
		if ri != rj {
			return ri < rj
		}
		return out[i].Box[0] < out[j].Box[0]
	})
	return out, nil
}

func spanBox(ws []OCRWord) (x0, y0, x1, y1 float64) {
	x0, y0, x1, y1 = math.Inf(1), math.Inf(1), math.Inf(-1), math.Inf(-1)
	for i := range ws {
		b := ws[i].Box
		x0, y0 = min(x0, b[0]), min(y0, b[1])
		x1, y1 = max(x1, b[0]+b[2]), max(y1, b[1]+b[3])
	}
	return x0, y0, x1, y1
}

// ocrGroup puts words in rows (vertical centres within half a text height) and splits a row where the gap exceeds its text
// height (Python's _lines).
func ocrGroup(words []OCRWord) [][]OCRWord {
	type row struct {
		w     []OCRWord
		yc, h float64
	}
	sorted := slices.Clone(words)
	sort.SliceStable(sorted, func(i, j int) bool {
		return sorted[i].Box[1]+sorted[i].Box[3]/2 < sorted[j].Box[1]+sorted[j].Box[3]/2
	})
	var rows []*row
	for _, wd := range sorted {
		yc, h := wd.Box[1]+wd.Box[3]/2, wd.Box[3]
		var found *row
		for _, r := range rows {
			if math.Abs(r.yc-yc) <= 0.5*max(h, r.h) {
				found = r
				break
			}
		}
		if found == nil {
			rows = append(rows, &row{yc: yc, h: h, w: []OCRWord{wd}})
			continue
		}
		found.w = append(found.w, wd)
		heights := make([]float64, len(found.w))
		for i := range found.w {
			heights[i] = found.w[i].Box[3]
		}
		slices.Sort(heights)
		found.h = heights[len(found.w)/2]
	}
	var out [][]OCRWord
	for _, r := range rows {
		ws := slices.Clone(r.w)
		sort.SliceStable(ws, func(i, j int) bool { return ws[i].Box[0] < ws[j].Box[0] })
		seg := []OCRWord{ws[0]}
		for _, wd := range ws[1:] {
			prev := seg[len(seg)-1]
			if wd.Box[0]-(prev.Box[0]+prev.Box[2]) > 1.0*r.h {
				out = append(out, seg)
				seg = nil
			}
			seg = append(seg, wd)
		}
		out = append(out, seg)
	}
	return out
}

// ocrOverlap is the intersection of two boxes over the smaller one's area.
func ocrOverlap(a, b [4]float64) float64 {
	iw := min(a[0]+a[2], b[0]+b[2]) - max(a[0], b[0])
	ih := min(a[1]+a[3], b[1]+b[3]) - max(a[1], b[1])
	if iw <= 0 || ih <= 0 {
		return 0.0
	}
	return iw * ih / max(1e-6, min(a[2]*a[3], b[2]*b[3]))
}

// ocrSameWord says two passes' overlapping readings are one word (one holds the other, or they are at least half alike), not two
// neighbours Tesseract boxed over each other.
func ocrSameWord(a, b string) bool {
	a, b = strings.ReplaceAll(ocrNorm(a), " ", ""), strings.ReplaceAll(ocrNorm(b), " ", "")
	if a == "" || b == "" {
		return true
	}
	return strings.Contains(b, a) || strings.Contains(a, b) || newSequenceMatcher([]rune(b)).ratio([]rune(a)) >= 0.5
}

func hasASCIIAlnumRun(s string, n int) bool {
	run := 0
	for _, r := range s {
		if r < 0x80 && (r >= 'A' && r <= 'Z' || r >= 'a' && r <= 'z' || r >= '0' && r <= '9') {
			run++
			if run >= n {
				return true
			}
		} else {
			run = 0
		}
	}
	return false
}

// isPyWord is Python's \w for one character: a letter, a number or the underscore.
func isPyWord(r rune) bool { return r == '_' || unicode.IsLetter(r) || unicode.IsNumber(r) }

// ocrNorm is Python's norm: NFKC, case folding, plain quotes, NFKD, and no combining marks, one character at a time.
func ocrNorm(s string) string {
	var out strings.Builder
	for _, r := range s {
		switch {
		case r >= 0xAC00 && r <= 0xD7A3: // a Hangul syllable: its jamo
			n := r - 0xAC00
			out.WriteRune(0x1100 + n/588)
			out.WriteRune(0x1161 + n%588/28)
			if n%28 != 0 {
				out.WriteRune(0x11A7 + n%28)
			}
		default:
			if text, ok := ocrNormExceptions[r]; ok {
				out.WriteString(text)
				continue
			}
			folded, ok := foldExceptions[r]
			if !ok {
				folded = string(unicode.ToLower(r))
			}
			for _, f := range folded {
				switch f {
				case 0x2018, 0x2019:
					out.WriteByte('\'')
				case 0x201c, 0x201d:
					out.WriteByte('"')
				default:
					out.WriteRune(f)
				}
			}
		}
	}
	return out.String()
}

// OCRTokens are the words of s as find compares them: normalized, split on white space, edge punctuation removed.
func OCRTokens(s string) []string {
	var out []string
	for _, field := range strings.FieldsFunc(ocrNorm(s), isPySpace) {
		if t := strings.TrimFunc(field, func(r rune) bool { return !isPyWord(r) }); t != "" {
			out = append(out, t)
		}
	}
	return out
}

// OCRFind are the matches of target in lines: exact first (the words spell it, or its letters split by OCR); else, with
// contains, the shortest run of words that holds it; else fuzzy (as many words, each at least 0.75 alike, the whole 0.8; three
// characters or more). Matches within 10 points of an earlier one's centre are dropped.
func OCRFind(lines []OCRLine, target string, contains bool) []OCRMatch {
	want := OCRTokens(target)
	if len(want) == 0 {
		return []OCRMatch{}
	}
	var exact, sub, fuzzy []OCRMatch
	joined := strings.Join(want, " ")
	glue := strings.Join(want, "")
	glueLen, joinedLen := len([]rune(glue)), len([]rune(joined))
	n := len(want)
	for li := range lines {
		ws := lines[li].Words
		tk := make([][]string, len(ws))
		flat := make([]string, len(ws))
		for i := range ws {
			for _, t := range OCRTokens(ws[i].Text) {
				// one-character tokens that are not part of the target are OCR noise
				if len([]rune(t)) > 1 || slices.Contains(want, t) {
					tk[i] = append(tk[i], t)
				}
			}
			flat[i] = strings.Join(tk[i], " ")
		}
		for i := range ws {
			var acc []string
			j := i
			for j < len(ws) && len(acc) < n {
				acc = append(acc, tk[j]...)
				j++
			}
			if slices.Equal(acc, want) {
				exact = append(exact, ocrSpan(ws, i, j, "exact"))
			} else { // a word split by OCR: the same letters without spaces
				glued, k := "", i
				for k < len(ws) && k < i+n+2 && len([]rune(glued)) < glueLen {
					glued += strings.Join(tk[k], "")
					k++
				}
				if glued == glue && k-i > n {
					exact = append(exact, ocrSpan(ws, i, k, "exact-joined"))
				}
			}
			if contains {
				for k := i + 1; k <= len(ws); k++ {
					if strings.Contains(strings.Join(flat[i:k], " "), joined) {
						if !strings.Contains(strings.Join(flat[i+1:k], " "), joined) {
							sub = append(sub, ocrSpan(ws, i, k, "contains"))
						}
						break
					}
				}
			}
			if joinedLen >= 3 {
				var got []string
				j := i
				for j < len(ws) && len(got) < n {
					got = append(got, tk[j]...)
					j++
				}
				if len(got) == n && !slices.Equal(got, want) {
					least := math.Inf(1)
					for x := range got {
						least = min(least, newSequenceMatcher([]rune(want[x])).ratio([]rune(got[x])))
					}
					r := newSequenceMatcher([]rune(joined)).ratio([]rune(strings.Join(got, " ")))
					if r >= ocrFuzzy && least >= 0.75 {
						m := ocrSpan(ws, i, j, "fuzzy")
						m.Ratio = pyRound(r, 2)
						fuzzy = append(fuzzy, m)
					}
				}
			}
		}
	}
	pool := exact
	if len(pool) == 0 {
		pool = sub
	}
	if len(pool) == 0 {
		pool = slices.Clone(fuzzy)
		sort.SliceStable(pool, func(i, j int) bool { return -pool[i].Ratio < -pool[j].Ratio })
	}
	out := []OCRMatch{}
	for _, m := range pool {
		near := false
		for _, o := range out {
			if math.Abs(m.C[0]-o.C[0]) < 10 && math.Abs(m.C[1]-o.C[1]) < 10 {
				near = true
				break
			}
		}
		if !near {
			out = append(out, m)
		}
	}
	return out
}

func ocrSpan(ws []OCRWord, i, j int, how string) OCRMatch {
	x0, y0, x1, y1 := spanBox(ws[i:j])
	texts := make([]string, 0, j-i)
	conf := math.Inf(1)
	for _, w := range ws[i:j] {
		texts = append(texts, w.Text)
		conf = min(conf, w.Conf)
	}
	return OCRMatch{Text: strings.Join(texts, " "), Conf: pyRound1(conf), How: how,
		Box: [4]float64{pyRound1(x0), pyRound1(y0), pyRound1(x1 - x0), pyRound1(y1 - y0)},
		C:   [2]float64{pyRound1((x0 + x1) / 2), pyRound1((y0 + y1) / 2)}}
}

// pyRound is Python's round(x, digits) of a float: the nearest decimal of the exact binary value, ties to even.
func pyRound(x float64, digits int) float64 {
	v, err := strconv.ParseFloat(strconv.FormatFloat(x, 'f', digits, 64), 64)
	if err != nil {
		return x
	}
	return v
}

func pyRound1(x float64) float64 { return pyRound(x, 1) }
