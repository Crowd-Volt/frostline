package status

import "testing"

// A device type is found by its id however the id is spaced or cased, by an id a slug would change, and by its model's names.
func TestResolveTypeFindsAnIDByItsSlugOrAsItIsWritten(t *testing.T) {
	t.Parallel()
	profiles := []Profile{{ID: "other", Name: "Other"}, {ID: "iphone-17-pro", Name: "Model A"}, {ID: "lab_unit", Name: "Model B", Covers: []string{"Model C"}}}
	for spec, want := range map[string]string{
		"iphone-17-pro": "iphone-17-pro", "iPhone 17 Pro": "iphone-17-pro", " IPHONE_17  PRO ": "iphone-17-pro", // the slug alone is the id
		"lab_unit": "lab_unit", "LAB_UNIT": "lab_unit", // the slug (lab-unit) is not the id, the words are
		"model b": "lab_unit", "Model-C": "lab_unit",
		"iphone 17": "", "": "", "  ": "",
	} {
		got, ok := resolveType(spec, profiles)
		if ok != (want != "") || got.ID != want {
			t.Errorf("%q: %q %v, want %q", spec, got.ID, ok, want)
		}
	}
}
