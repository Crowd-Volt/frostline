package inputverbs

import (
	"testing"

	"frostline/schema"
)

// catalog is the compiled schema.
func catalog(t *testing.T) *schema.Catalog {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	return &cat
}
