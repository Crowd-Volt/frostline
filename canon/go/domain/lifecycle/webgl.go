package lifecycle

import (
	"slices"
	"strings"
)

// WebGLSetting is an app's saved WebGL setting, kept by bundle id: whether every up of it takes WebGL (On), and who
// decided: the app, which asked while WebGL was off (WebGLLearned), or a caller's up --variant webgl or nowebgl
// (WebGLSet). An app with no setting starts with WebGL off and may learn it. A set off is never learned again.
type WebGLSetting struct {
	By string `json:"by"`
	On bool   `json:"on"`
}

// Who decided a WebGLSetting.
const (
	WebGLLearned = "learned"
	WebGLSet     = "set"
)

// WebGLSaid is the setting a launch variant names: nowebgl, which wins as the launch takes it, or webgl. said is false
// for a variant that names neither.
func WebGLSaid(variant string) (on, said bool) {
	words := strings.FieldsFunc(variant, func(r rune) bool { return r == '+' || r == ',' || r == ' ' })
	if slices.Contains(words, "nowebgl") {
		return false, true
	}
	return true, slices.Contains(words, "webgl")
}

// Brief is the setting in a list: "WebGL on (learned)", "WebGL on (set)" or "WebGL off (set)".
func (s WebGLSetting) Brief() string {
	state := "off"
	if s.On {
		state = "on"
	}
	return "WebGL " + state + " (" + s.By + ")"
}

// Sentence is the setting as status says it, with the way to change it.
func (s WebGLSetting) Sentence() string {
	switch {
	case !s.On:
		return "off at every up of this app (set); --variant webgl turns it on"
	case s.By == WebGLLearned:
		return "on at every up of this app (learned: it asked for it); --variant nowebgl turns it off"
	}
	return "on at every up of this app (set); --variant nowebgl turns it off"
}

// WithoutWebGL is a variant without the words that name a WebGL setting: what a recipe's replay still decides of an app
// that has a saved one.
func WithoutWebGL(variant string) string {
	kept := slices.DeleteFunc(strings.Split(variant, "+"), func(w string) bool { return w == "webgl" || w == "nowebgl" })
	return strings.Join(kept, "+")
}
