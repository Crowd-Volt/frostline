package observeverbs_test

import (
	"testing"

	"frostline/schema"
	"frostline/service"
	observeverbs "frostline/service/verbs/observe"
)

// A compare runs in the caller's front. A core that is asked for one (a front that does not know the flags) must refuse: a plain
// look would exit 0 and read as a passed compare.
func TestCoreRefusesALookCompare(t *testing.T) {
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	decode := service.SchemaDecoder(&catalog, "look")
	for _, raw := range []schema.RawArgs{
		{"compare": []byte(`"base.png"`)}, {"tolerance": []byte(`3`)}, {"threshold": []byte(`0.5`)},
		{"mask": []byte(`["status-bar"]`)}, {"mask_label": []byte(`["Clock"]`)}, {"diff_out": []byte(`"d.png"`)},
	} {
		encoded, err := schema.EncodeArgs("look", raw)
		if err != nil {
			t.Fatal(err)
		}
		args, err := decode(encoded)
		if err != nil {
			t.Fatal(err)
		}
		if failure := observeverbs.LookUsage(args); failure == nil {
			t.Errorf("%s was accepted", encoded)
		}
	}
}
