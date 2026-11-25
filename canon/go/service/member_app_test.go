package service

import "testing"

func TestMemberUploadRegistryNamespace(t *testing.T) {
	decode := SchemaDecoders(catalog(t))["add"]
	for raw, allowed := range map[string]bool{
		`{"source":"/caller/Demo.app"}`:                                true,
		`{"source":"/caller/Demo.app","name":"Demo"}`:                  true,
		`{"source":"/caller/Demo.app","name":"alice/Demo"}`:            true,
		`{"source":"/caller/Demo.app","name":"bob/Demo"}`:              false,
		`{"source":"/caller/Demo.app","name":"al/Demo"}`:               false,
		`{"source":"/caller/Demo.app","name":"Alice/Demo"}`:            false,
		`{"source":"/caller/Demo.app","name":"alicex/Demo"}`:           false,
		`{"source":"/caller/Demo.app","shared":true}`:                  false,
		`{"source":"/caller/Demo.app","name":"bob/Demo","force":true}`: false,
	} {
		t.Run(raw, func(t *testing.T) {
			args, err := decode([]byte(raw))
			if err != nil {
				t.Fatal(err)
			}
			if err = checkMemberAddNamespace(args, "alice"); (err == nil) != allowed {
				t.Fatalf("allowed = %t, want %t: %v", err == nil, allowed, err)
			}
		})
	}
}

func TestMemberUploadNamespaceRejectsMissingIdentityAndWrongArgs(t *testing.T) {
	cat := catalog(t)
	add, err := SchemaDecoder(cat, "add")([]byte(`{"source":"/caller/Demo.app"}`))
	if err != nil {
		t.Fatal(err)
	}
	up, err := SchemaDecoder(cat, "up")([]byte(`{"target":"Demo"}`))
	if err != nil {
		t.Fatal(err)
	}
	if checkMemberAddNamespace(add, "") == nil || checkMemberAddNamespace(add, "demo.app") == nil ||
		checkMemberAddNamespace(nil, "alice") == nil || checkMemberAddNamespace(up, "alice") == nil {
		t.Fatal("allowed an invalid member upload identity or argument type")
	}
}
