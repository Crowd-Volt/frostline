package observeverbs

import (
	"strings"
	"testing"

	"frostline/domain/observe"
)

// A look names what answers Face ID's sheet, on the phone it was asked of; another sheet of iOS's has only its own buttons.
func TestALookSaysWhatAnswersASheet(t *testing.T) {
	t.Parallel()
	if said := AnswerSheet(nil, "p"); !said.IsZero() {
		t.Errorf("no sheet: %+v", said)
	}
	face := AnswerSheet(&observe.SystemSheet{Name: "Touch ID", Service: observe.FaceIDSheet}, "p")
	if face.Next != "frostline --device p device face-id match" || len(face.Or) != 1 || face.Or[0] != "frostline --device p device face-id no-match" ||
		!strings.Contains(face.Hint, "Touch ID") {
		t.Errorf("Face ID's: %+v", face)
	}
	other := AnswerSheet(&observe.SystemSheet{Name: "com.example.Sheet", Service: "com.example.Sheet"}, "p")
	if other.Next != "" || len(other.Or) != 0 || !strings.Contains(other.Hint, "com.example.Sheet") || strings.Contains(other.Hint, "face-id") {
		t.Errorf("another: %+v", other)
	}
}
