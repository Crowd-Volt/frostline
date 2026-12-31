package review

import (
	"regexp"
	"slices"
	"strings"
)

// Parts of the system that lie over an app: the status bar and the keyboard. Their doing is not the app's.
//
//nolint:gochecknoglobals // constant patterns and lists
var (
	system       = regexp.MustCompile(`^(_UI|STUI)StatusBar|KBKey$|^UIKeyboardLayoutStar|RemoteKeyboardPlaceholder|^UIKeyboardDock`)
	statusBar    = regexp.MustCompile(`^(_UI|STUI)StatusBar`)
	keyboard     = regexp.MustCompile(`^UIKeyboardLayoutStar`)
	buttonState  = regexp.MustCompile(`button`)
	buttonClass  = regexp.MustCompile(`Button`)
	namedButton  = regexp.MustCompile(`(?i)button$`)
	tabName      = regexp.MustCompile(`^(.+), tab, \d+ of \d+$`)
	pictureFile  = regexp.MustCompile(`(?i)\.(?:png|jpe?g|webp|gif|svg|pdf|heic)$|@\dx$`)
	extension    = regexp.MustCompile(`(?:@\dx)?\.\w+$`)
	scaleSuffix  = regexp.MustCompile(`@\dx$`)
	pictureWord  = regexp.MustCompile(space + `*\b(?:image|picture|img|photo|icon)$`)
	iconWord     = regexp.MustCompile(`(?i)icons?\b`)
	theWord      = regexp.MustCompile(`^The `)
	articles     = regexp.MustCompile(`^(?:The|A|Something)\b`)
	namedPart    = regexp.MustCompile(`^(.+) (button|tab)$`)
	headingID    = regexp.MustCompile(`(?i)heading|title`)
	headerState  = regexp.MustCompile(`header`)
	noLetters    = regexp.MustCompile(`[^\p{L}]`)
	noTitleState = regexp.MustCompile(`button|axhidden`)
	kindsOf      = []struct {
		class *regexp.Regexp
		name  string
	}{
		{regexp.MustCompile(`(?i)Text(?:Field|View|Input)`), "Field"},
		{regexp.MustCompile(`(?i)Switch`), "Switch"},
		{regexp.MustCompile(`(?i)Image`), "Image"},
		{regexp.MustCompile(`(?i)Button`), "Button"},
		{regexp.MustCompile(`(?i)Paragraph|Label|Text`), "Text"},
	}
)

// barMost is how far down the phone's own status bar goes, in points. An app gives its views any class it likes, and what is the phone's is not
// compared: so a class alone makes no status bar.
const barMost = 62

func isStatusBar(e *Element) bool {
	return statusBar.MatchString(e.Class) && e.Frame.bottom() <= barMost
}

// partOfScreen: a name covers what is inside an element only while the element is a part of the screen and not most of it.
const partOfScreen = 0.25

func kindOf(class string) string {
	for _, k := range kindsOf {
		if k.class.MatchString(class) {
			return k.name
		}
	}
	return ""
}

// nameOf is a name that stays the same from run to run, for keys.
func nameOf(tree []Element, i int) string {
	e := &tree[i]
	if own := e.words(); own != "" {
		return own
	}
	if e.ID != "" {
		return e.ID
	}
	kind := kindOf(e.Class)
	if kind == "" {
		kind = "Something"
	}
	for p := e.Up; p >= 0; p = tree[p].Up {
		if tree[p].Label != "" {
			return kind + " in " + tree[p].Label
		}
		if tree[p].ID != "" {
			return kind + " in " + tree[p].ID
		}
	}
	return kind
}

// pictureName: an app often names a picture by its file. Nobody else calls it that.
func pictureName(file string) string {
	base := file[strings.LastIndexByte(file, '/')+1:]
	own := pictureWord.ReplaceAllString(split(scaleSuffix.ReplaceAllString(extension.ReplaceAllString(base, ""), "")), "")
	switch {
	case own == "":
		return "A picture"
	case iconWord.MatchString(file):
		return "The " + own + " icon"
	}
	return "The " + own + " picture"
}

// callIt is what a person would call this element.
func callIt(tree []Element, i int) string {
	e := &tree[i]
	said := e.words()
	if tab := tabName.FindStringSubmatch(said); tab != nil {
		return tab[1] + " tab"
	}
	if said != "" {
		button := buttonState.MatchString(e.State) || buttonClass.MatchString(e.Class)
		if button && length(said) <= 40 && !namedButton.MatchString(said) {
			return said + " button"
		}
		return said
	}
	if pictureFile.MatchString(e.ID) {
		return pictureName(e.ID)
	}
	if own := split(e.ID); own != "" {
		return "The " + own
	}
	what := "Something"
	switch kind := strings.ToLower(kindOf(e.Class)); kind {
	case "":
	case "image":
		what = "A picture"
	default:
		what = "A " + kind
	}
	for p := e.Up; p >= 0; p = tree[p].Up {
		if tree[p].words() != "" || tree[p].ID != "" {
			return what + " in " + theWord.ReplaceAllString(callIt(tree, p), "the ")
		}
	}
	return what
}

// within is an element in the middle of a sentence.
func within(tree []Element, i int) string {
	said, call := tree[i].words(), callIt(tree, i)
	if said == "" {
		return articles.ReplaceAllStringFunc(call, strings.ToLower)
	}
	if part := namedPart.FindStringSubmatch(call); part != nil && call != said {
		return "the “" + clipped(part[1], 60) + "” " + part[2]
	}
	return "“" + clipped(said, 60) + "”"
}

// namesFor is every name an agent could have used for an element.
func namesFor(tree []Element, i int, screen float64) []string {
	out := []string{tree[i].ID, tree[i].Label, tree[i].Value}
	for p := tree[i].Up; p >= 0; p = tree[p].Up {
		if tree[p].Frame.area() < screen*partOfScreen {
			out = append(out, tree[p].ID, tree[p].Label)
		}
	}
	return slices.DeleteFunc(out, func(s string) bool { return s == "" })
}

// unique keeps the first of each text.
func unique(list []string) []string {
	seen := map[string]bool{}
	return slices.DeleteFunc(list, func(s string) bool {
		again := seen[s]
		seen[s] = true
		return again
	})
}

// inButton is whether an element is a button or part of one.
func inButton(tree []Element, i int) bool {
	for n := 0; i >= 0 && n <= len(tree); n++ {
		if buttonState.MatchString(tree[i].State) {
			return true
		}
		i = tree[i].Up
	}
	return false
}

// calledOf is a screen's name for a person who reads about it: its heading, or the title in its bar, or the largest text that is no button
// and no single letter. It falls back to titleOf.
func calledOf(tree []Element) string {
	var own []*Element
	for i := range tree {
		e := &tree[i]
		letters := strings.Count(e.Label, "") - 1 - len(noLetters.FindAllString(e.Label, -1))
		if system.MatchString(e.Class) || letters < 2 || length(e.Label) > 60 || e.Frame[1] < 40 || strings.Contains(e.State, "axhidden") || inButton(tree, i) {
			continue
		}
		if headingID.MatchString(e.ID) || headerState.MatchString(e.State) {
			return trim(spaces.ReplaceAllString(e.Label, " "))
		}
		own = append(own, e)
	}
	for _, e := range own {
		if e.Class == "UILabel" && e.Frame[1] >= 50 && e.Frame.bottom() <= 110 && e.Frame[3] <= 34 {
			return trim(spaces.ReplaceAllString(e.Label, " "))
		}
	}
	var top *Element
	for _, e := range own {
		if e.Frame[1] < 440 && (top == nil || e.Frame[3] > top.Frame[3] || e.Frame[3] == top.Frame[3] && e.Frame[1] < top.Frame[1]) {
			top = e
		}
	}
	if top == nil {
		return titleOf(tree)
	}
	return trim(spaces.ReplaceAllString(top.Label, " "))
}

// titleOf is what a person would call this screen: its heading if the app names one, or else the largest line in the upper half,
// since that is where a title sits.
func titleOf(tree []Element) string {
	var own []*Element
	for i := range tree {
		e := &tree[i]
		if !system.MatchString(e.Class) && e.Label != "" && length(e.Label) <= 60 && e.Frame[1] >= 40 && !noTitleState.MatchString(e.State) {
			own = append(own, e)
		}
	}
	var top *Element
	for _, e := range own {
		if headingID.MatchString(e.ID) || headerState.MatchString(e.State) {
			top = e
			break
		}
	}
	if top == nil {
		for _, e := range own {
			if e.Frame[1] < 440 && (top == nil || e.Frame[3] > top.Frame[3] || e.Frame[3] == top.Frame[3] && e.Frame[1] < top.Frame[1]) {
				top = e
			}
		}
	}
	if top == nil && len(own) > 0 {
		top = own[0]
	}
	for i := 0; top == nil && i < len(tree); i++ {
		if !system.MatchString(tree[i].Class) && tree[i].Label != "" {
			top = &tree[i]
		}
	}
	if top != nil {
		if title := cut(spaces.ReplaceAllString(top.Label, " "), 60); title != "" {
			return title
		}
	}
	return "Screen"
}
