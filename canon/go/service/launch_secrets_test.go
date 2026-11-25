package service

import "testing"

func TestLaunchSecretsBindToUpReferences(t *testing.T) {
	decode := SchemaDecoders(catalog(t))["up"]
	for name, tc := range map[string]struct {
		secrets map[string]string
		args    string
		allowed bool
	}{
		"public launch": {secrets: nil, args: "{\"target\":\"Demo\"}", allowed: true},
		"matching":      {secrets: map[string]string{"fixture.password": "value"}, args: "{\"app_arg\":[{\"secret\":\"fixture.password\"},\"plain\"],\"secret_env\":[\"PASS=fixture.password\"]}", allowed: true},
		"missing":       {secrets: nil, args: "{\"app_arg\":[{\"secret\":\"name\"}]}", allowed: false},
		"unused":        {secrets: map[string]string{"name": "value"}, args: "{\"target\":\"Demo\"}", allowed: false},
		"mismatched":    {secrets: map[string]string{"wrong": "value"}, args: "{\"secret_env\":[\"PASS=name\"]}", allowed: false},
		"raw path":      {secrets: nil, args: "{\"secrets\":\"/host/secret.json\"}", allowed: false},
		"raw stdin":     {secrets: nil, args: "{\"secrets\":\"-\"}", allowed: false},
		"env syntax":    {secrets: map[string]string{"name": "value"}, args: "{\"secret_env\":[\"name\"]}", allowed: false},
	} {
		t.Run(name, func(t *testing.T) {
			args, err := decode([]byte(tc.args))
			if err != nil {
				t.Fatal(err)
			}
			if err := CheckLaunchSecrets(args, tc.secrets); (err == nil) != tc.allowed {
				t.Fatalf("allowed=%t, got %v", tc.allowed, err)
			}
		})
	}
}
