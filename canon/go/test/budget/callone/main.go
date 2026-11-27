// Command callone makes one call the way the front does (connect, send the call, copy out/err frames, exit with the exit
// frame's code) and writes the exit frame's device_ns to fd 3 when CALLONE_TIMING_FD=3. Arguments: SOCKET VERB ARGS [DEVICE]. It stands in for the Go front in the budget
// test until W1-front lands. Test use only.
package main

import (
	"context"
	"crypto/rand"
	"encoding/json"
	"fmt"
	"image/png"
	"net"
	"os"
	"runtime/metrics"
	"strconv"
	"time"

	"frostline/api/wire"
)

func main() {
	if len(os.Args) != 4 && len(os.Args) != 5 {
		os.Exit(2)
	}
	c, err := (&net.Dialer{}).DialContext(context.Background(), "unix", os.Args[1])
	if err != nil {
		os.Exit(70)
	}
	u, ok := c.(*net.UnixConn)
	if !ok {
		os.Exit(70)
	}
	w := wire.NewClientConn(u)
	if w.SetReadDeadline(time.Now().Add(120*time.Second)) != nil {
		os.Exit(70)
	}
	call := wire.Call{V: 1, ID: wire.CallID(rand.Text()), Verb: wire.VerbName(os.Args[2]), Args: json.RawMessage(os.Args[3]), Reply: wire.ReplyText,
		Output: wire.OutputJSON, Cwd: "/"}
	if len(os.Args) == 5 {
		call.Device = wire.DeviceID(os.Args[4])
	}
	if w.Send(call) != nil {
		os.Exit(70)
	}
	requirePNG := os.Getenv("CALLONE_REQUIRE_PNG") == "1"
	gotPNG := false
	for {
		f, files, err := w.Recv()
		if err != nil {
			os.Exit(71)
		}
		if artifact, ok := f.(wire.Artifact); requirePNG && ok && artifact.Name == "path" && len(files) == 1 {
			info, pngErr := png.DecodeConfig(files[0])
			gotPNG = pngErr == nil && info.Width > 0 && info.Height > 0
		}
		for _, file := range files {
			_ = file.Close()
		}
		switch v := f.(type) {
		case wire.Out:
			_, _ = os.Stdout.Write(v.B64)
		case wire.Err:
			_, _ = os.Stderr.Write(v.B64)
		case wire.Exit:
			if v.Error != nil {
				_, _ = fmt.Fprintln(os.Stderr, v.Error)
			}
			if fd, parseErr := strconv.ParseUint(os.Getenv("CALLONE_TIMING_FD"), 10, 31); parseErr == nil && fd >= 3 {
				if side := os.NewFile(uintptr(fd), "timing"); side != nil {
					_, _ = side.WriteString(strconv.FormatInt(v.Timing.DeviceNS, 10))
					_ = side.Close()
				}
			}
			if os.Getenv("FROSTLINE_BUDGET_COLLECT") == "1" {
				sample := []metrics.Sample{{Name: "/gc/heap/allocs:objects"}}
				metrics.Read(sample)
				_, _ = fmt.Fprintf(os.Stderr, "budget-client %d\n", sample[0].Value.Uint64())
			}
			if requirePNG && v.Code == 0 && !gotPNG {
				fmt.Fprintln(os.Stderr, "core call did not deliver a PNG file artifact")
				os.Exit(72)
			}
			os.Exit(v.Code)
		default:
		}
	}
}
