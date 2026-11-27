package lforward

import (
	"errors"
	"testing"
)

func TestParseSpec(t *testing.T) {
	for _, c := range []struct {
		args []string
		want Spec
	}{
		{[]string{"8081"}, Spec{ID: "8081", Port: 8081, To: "localhost:8081"}},
		{[]string{"api.example.test:443"}, Spec{ID: "443", Port: 443, Name: "api.example.test", To: "api.example.test:443"}},
		{[]string{"API.Example.test:443", "--to", "127.0.0.1:9443"}, Spec{ID: "443", Port: 443, Name: "api.example.test", To: "127.0.0.1:9443"}},
		{[]string{"8081", "--as", "metro.example.test"}, Spec{ID: "8081", Port: 8081, Name: "metro.example.test", To: "localhost:8081"}},
		{[]string{"--localhost", "8081"}, Spec{ID: "8081", Port: 8081, To: "localhost:8081", Localhost: true}},
	} {
		got, err := ParseSpec(c.args)
		if err != nil || got != c.want {
			t.Errorf("%q: %+v, %v; want %+v", c.args, got, err, c.want)
		}
	}
	for _, bad := range [][]string{
		nil, {"0"}, {"65536"}, {"08081"}, {"localhost:8081"}, {"nodots:80"}, {"1.2.3.4:80"}, {"8081", "--to"}, {"8081", "--to", "*:80"},
		{"8081", "--to", "host:80-90"}, {"8081", "--to", "host:99999"}, {"a:80", "b:81"}, {"-x"},
	} {
		if _, err := ParseSpec(bad); !errors.Is(err, ErrUsage) {
			t.Errorf("%q was accepted", bad)
		}
	}
}

func TestParseTargetNamesOneHostAndOnePort(t *testing.T) {
	if got, err := ParseTarget("Metro.LOCAL:8081"); err != nil || got != "metro.local:8081" {
		t.Fatalf("%q %v", got, err)
	}
	if got, err := ParseTarget("[::1]:8081"); err != nil || got != "[::1]:8081" {
		t.Fatalf("%q %v", got, err)
	}
	for _, bad := range []string{"", "host", "host:", "host:0", "*:80", "10.0.0.0/8:80", "a b:80", ":80"} {
		if _, err := ParseTarget(bad); err == nil {
			t.Errorf("%q was accepted", bad)
		}
	}
	if host, port := SplitTarget("[::1]:8081"); host != "::1" || port != 8081 {
		t.Fatalf("%q %d", host, port)
	}
}
