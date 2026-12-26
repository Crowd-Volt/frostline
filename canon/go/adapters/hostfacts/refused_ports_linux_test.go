package hostfacts

import (
	"encoding/binary"
	"encoding/json"
	"io"
	"net"
	"path/filepath"
	"reflect"
	"testing"

	"frostline/ports"
)

// The question and its answer are frostline_nsd.op_localhost_asked's; a service that refuses, or is not there, has nothing to tell.
func TestRefusedPortsAsksTheNamespaceService(t *testing.T) {
	socket := filepath.Join(t.TempDir(), "s")
	listener, err := net.Listen("unix", socket) //nolint:noctx // the test's own socket
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = listener.Close() }()
	answers := make(chan string, 1)
	asked := make(chan map[string]any, 1)
	go func() {
		for {
			conn, aerr := listener.Accept()
			if aerr != nil {
				return
			}
			var size uint32
			_ = binary.Read(conn, binary.BigEndian, &size)
			body := make([]byte, size)
			_, _ = io.ReadFull(conn, body)
			var request map[string]any
			_ = json.Unmarshal(body, &request)
			asked <- request
			answer := <-answers
			_ = binary.Write(conn, binary.BigEndian, uint32(len(answer))) //nolint:gosec // a short text
			_, _ = conn.Write([]byte(answer))
			_ = conn.Close()
		}
	}()
	look := RefusedPorts(socket)
	for answer, want := range map[string][]ports.RefusedPort{
		`{"ok":true,"walled":true,"ports":[["tcp",3000,"localhost"],["udp",5353,"address"]]}`: {{Protocol: "tcp", Port: 3000, Asked: "localhost"}, {Protocol: "udp", Port: 5353, Asked: "address"}},
		`{"ok":true,"walled":false,"ports":[]}`:                                               {},
		`{"ok":false,"code":"protocol","err":"unknown operation"}`:                            nil, // an older service
	} {
		answers <- answer
		if got := look(t.Context(), "ios-linux-app-x.service"); !reflect.DeepEqual(got, want) {
			t.Errorf("%s: %v, want %v", answer, got, want)
		}
		if request := <-asked; request["op"] != "localhost.asked" || request["unit"] != "ios-linux-app-x.service" {
			t.Errorf("asked %v", request)
		}
	}
	if got := RefusedPorts(filepath.Join(t.TempDir(), "none"))(t.Context(), "x"); got != nil {
		t.Errorf("no service: %v", got)
	}
}
