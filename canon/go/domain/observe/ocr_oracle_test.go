package observe

import (
	"crypto/sha256"
	_ "embed"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"slices"
	"testing"
)

// testdata/ocr_oracle.json is Python's OCR over synthetic frames and recorded passes (testdata/ocr_oracle_gen.py, run from
// canon/stack/tools with OUT set): the images it hands Tesseract, the arguments of each pass, the lines it merges from the passes'
// TSV, find over lines, and tokens.
//
//go:embed testdata/ocr_oracle.json
var ocrOracleJSON []byte

type ocrOracleWord struct {
	Text string     `json:"text"`
	Pass string     `json:"pass"`
	Box  [4]float64 `json:"box"`
	Conf float64    `json:"conf"`
}

type ocrOracleLine struct {
	Text  string          `json:"text"`
	Words []ocrOracleWord `json:"words"`
	Box   [4]float64      `json:"box"`
	Conf  float64         `json:"conf"`
}

type ocrOracleMatch struct {
	Text  string     `json:"text"`
	How   string     `json:"how"`
	Box   [4]float64 `json:"box"`
	C     [2]float64 `json:"c"`
	Conf  float64    `json:"conf"`
	Ratio float64    `json:"ratio"`
}

type ocrOracle struct {
	Passes struct {
		Frame string `json:"frame"`
		Runs  []struct {
			Name string   `json:"name"`
			Omp  string   `json:"omp"`
			Sha  string   `json:"sha"`
			Argv []string `json:"argv"`
		} `json:"runs"`
	} `json:"passes"`
	Images []struct {
		Name   string `json:"name"`
		RGBA   string `json:"rgba"`
		Images []struct {
			Tag   string `json:"tag"`
			Sha   string `json:"pgm_sha256"`
			W     int    `json:"w"`
			H     int    `json:"h"`
			Scale int    `json:"scale"`
		} `json:"images"`
		W int `json:"w"`
		H int `json:"h"`
	} `json:"images"`
	Merges []struct {
		Passes map[string]string `json:"passes"`
		Lines  []ocrOracleLine   `json:"lines"`
	} `json:"merges"`
	FindLines [][]struct {
		Words []ocrOracleWord `json:"words"`
	} `json:"find_lines"`
	Finds []struct {
		Target   string           `json:"target"`
		Matches  []ocrOracleMatch `json:"matches"`
		Lines    int              `json:"lines"`
		Contains bool             `json:"contains"`
	} `json:"finds"`
	Tokens []struct {
		S      string   `json:"s"`
		Tokens []string `json:"tokens"`
	} `json:"tokens"`
}

func loadOCROracle(t *testing.T) *ocrOracle {
	t.Helper()
	var o ocrOracle
	if err := json.Unmarshal(ocrOracleJSON, &o); err != nil {
		t.Fatal(err)
	}
	return &o
}

func pgmSum(im *OCRImage) string {
	sum := sha256.Sum256(im.PGM())
	return hex.EncodeToString(sum[:])
}

func TestOCRImagesEqualPython(t *testing.T) {
	t.Parallel()
	o := loadOCROracle(t)
	for _, frame := range o.Images {
		raw, err := base64.StdEncoding.DecodeString(frame.RGBA)
		if err != nil {
			t.Fatal(err)
		}
		got := OCRImages(raw, frame.W, frame.H)
		if len(got) != len(frame.Images) {
			t.Fatalf("%s: %d images, Python %d", frame.Name, len(got), len(frame.Images))
		}
		for i, want := range frame.Images {
			im := &got[i]
			if im.Tag != want.Tag || im.Width != want.W || im.Height != want.H || want.Scale != OCRScale || pgmSum(im) != want.Sha {
				t.Errorf("%s %s: %dx%d differs from Python's %dx%d image", frame.Name, want.Tag, im.Width, im.Height, want.W, want.H)
			}
		}
	}
	if len(o.Images) < 8 {
		t.Fatalf("only %d recorded frames", len(o.Images))
	}
}

func TestTesseractArgsEqualPython(t *testing.T) {
	t.Parallel()
	o := loadOCROracle(t)
	if len(o.Passes.Runs) != 4 {
		t.Fatalf("%d recorded passes, Python runs 4", len(o.Passes.Runs))
	}
	for _, run := range o.Passes.Runs {
		psm := 3
		if run.Argv[3] == "11" {
			psm = 11
		}
		if got := TesseractArgs(run.Name, psm); !slices.Equal(got, run.Argv) || run.Omp != "1" {
			t.Errorf("argv %q, Python %q (OMP_THREAD_LIMIT %q)", got, run.Argv, run.Omp)
		}
	}
	if !slices.Equal(OCRPSMs(), []int{3, 11}) {
		t.Errorf("page segmentations %v", OCRPSMs())
	}
}

func oracleWords(ws []ocrOracleWord) []OCRWord {
	out := make([]OCRWord, len(ws))
	for i, w := range ws {
		out[i] = OCRWord(w)
	}
	return out
}

func TestOCRLinesEqualPython(t *testing.T) {
	t.Parallel()
	o := loadOCROracle(t)
	lines := 0
	for n, m := range o.Merges {
		var passes []OCRPass
		for _, tag := range []string{"g3", "g11", "c3", "c11"} {
			passes = append(passes, OCRPass{Tag: tag, TSV: m.Passes[tag]})
		}
		got, err := OCRLines(passes)
		if err != nil {
			t.Fatalf("merge %d: %v", n, err)
		}
		if len(got) != len(m.Lines) {
			t.Errorf("merge %d: %d lines, Python %d", n, len(got), len(m.Lines))
			continue
		}
		for i, want := range m.Lines {
			g := got[i]
			if g.Text != want.Text || g.Conf != want.Conf || g.Box != want.Box || !slices.Equal(g.Words, oracleWords(want.Words)) {
				t.Errorf("merge %d line %d: %+v, Python %+v", n, i, g, want)
			}
		}
		lines += len(got)
	}
	if lines < 200 {
		t.Fatalf("only %d recorded lines", lines)
	}
}

func TestOCRFindEqualsPython(t *testing.T) {
	t.Parallel()
	o := loadOCROracle(t)
	found := 0
	for _, f := range o.Finds {
		var lines []OCRLine
		for _, ln := range o.FindLines[f.Lines] {
			lines = append(lines, OCRLine{Words: oracleWords(ln.Words)})
		}
		got := OCRFind(lines, f.Target, f.Contains)
		want := make([]OCRMatch, len(f.Matches))
		for i, m := range f.Matches {
			want[i] = OCRMatch(m)
		}
		if !slices.Equal(got, want) {
			t.Errorf("find %q (contains %v) in lines %d: %+v, Python %+v", f.Target, f.Contains, f.Lines, got, want)
		}
		if len(want) != 0 {
			found++
		}
	}
	if len(o.Finds) < 1000 || found < 100 {
		t.Fatalf("only %d recorded finds, %d with a match", len(o.Finds), found)
	}
}

func TestOCRTokensEqualPython(t *testing.T) {
	t.Parallel()
	o := loadOCROracle(t)
	for _, tc := range o.Tokens {
		if got := OCRTokens(tc.S); !slices.Equal(got, tc.Tokens) && (len(got) != 0 || len(tc.Tokens) != 0) {
			t.Errorf("tokens %q: %q, Python %q", tc.S, got, tc.Tokens)
		}
	}
	if len(o.Tokens) < 1000 {
		t.Fatalf("only %d recorded strings", len(o.Tokens))
	}
}
