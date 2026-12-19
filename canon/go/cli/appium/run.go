package appium

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"strconv"
	"time"

	"frostline/internal/sampler"
)

// Env is what a run needs from the front.
type Env struct {
	// Call runs one command of this front as the caller on device and is its exit code and JSON answer (cli/selfcall).
	Call   func(ctx context.Context, device string, args []string, progress io.Writer) (int, []byte)
	Status func(ctx context.Context, url string) (Status, error) // one GET of WebDriverAgent's /status
	Free   func(port int) bool
	// Owned is nil when no socket listening on port belongs to another account: checked once WebDriverAgent
	// answers, before the capabilities are printed, so a port another account took first never gets the person's commands.
	Owned  func(port int) error
	Stdout io.Writer
	Stderr io.Writer
	// TempDir holds the run's products folder; it is removed when the run ends.
	TempDir   string
	Poll      time.Duration
	ReadyWait time.Duration // how long WebDriverAgent may take to answer (a first launch builds the device's caches)
	JSON      bool
}

// Status is what a run reads from WebDriverAgent's /status.
type Status struct {
	Version string // the device's iOS version
	Ready   bool
}

// Ready is the line a run prints once WebDriverAgent answers.
type Ready struct {
	Event        string       `json:"event"`
	WDAURL       string       `json:"wda_url"`
	MJPEGURL     string       `json:"mjpeg_url"`
	Device       string       `json:"device"`
	BundleID     string       `json:"bundle_id"`
	Version      string       `json:"platform_version"`
	Capabilities Capabilities `json:"capabilities"`
}

// Failure is a run that ends before or after WebDriverAgent answered.
type Failure struct {
	Kind, Message string
	Code          int
}

// Capabilities is the Appium capability set for a WebDriverAgent that is already running: the XCUITest driver uses it as it is
// and starts nothing itself. No app, bundleId or otherApps: the driver would install through a Mac's tools; the session starts
// the app with mobile: launchApp.
type Capabilities struct {
	PlatformName      string `json:"platformName"`
	AutomationName    string `json:"appium:automationName"`
	UDID              string `json:"appium:udid"`
	PlatformVersion   string `json:"appium:platformVersion"`
	WebDriverAgentURL string `json:"appium:webDriverAgentUrl"`
	SkipLogCapture    bool   `json:"appium:skipLogCapture"`
	NoReset           bool   `json:"appium:noReset"`
}

// Caps is the capability set for the WebDriverAgent at url on a device of iOS version.
func Caps(url, version string) Capabilities {
	return Capabilities{PlatformName: "iOS", AutomationName: "XCUITest", UDID: "frostline", PlatformVersion: version,
		WebDriverAgentURL: url, SkipLogCapture: true, NoReset: true}
}

// Run stages the products, runs them as a UI test on device, and holds the device until the test ends or ctx is done (Ctrl-C).
func Run(ctx context.Context, o *Options, device string, env *Env) (code int, failure *Failure) {
	for _, port := range []int{o.Port, o.Port + mjpegOffset} {
		if !env.Free(port) {
			return 2, &Failure{Kind: "usage", Code: 2,
				Message: "127.0.0.1:" + strconv.Itoa(port) + " is in use (another WebDriverAgent?): pass --port"}
		}
	}
	// the run takes its device down at the end, so it starts only on a device that is not up: never one of the person's own
	if problem := deviceUp(ctx, env, device); problem != nil {
		return problem.Code, problem
	}
	stage, err := os.MkdirTemp(env.TempDir, "frostline-appium-")
	if err != nil {
		return 1, &Failure{Kind: "infra", Message: "cannot make the products folder: " + err.Error(), Code: 1}
	}
	defer func() { _ = os.RemoveAll(stage) }()
	appID, err := Stage(ctx, o, stage)
	if err != nil {
		if ctx.Err() != nil {
			return 130, &Failure{Kind: "interrupted", Message: "stopped while staging", Code: 130}
		}
		return 2, &Failure{Kind: "usage", Message: err.Error(), Code: 2}
	}
	defer func() { // the test's own end can return before its device is gone (MEASURED: listed for ~3 s after Ctrl-C)
		if problem := settle(context.WithoutCancel(ctx), env, device); problem != "" && failure == nil {
			code, failure = 1, &Failure{Kind: "infra", Code: 1, Message: "the device " + device + " did not stop: " + problem}
		}
	}()
	runCtx, stop := context.WithCancel(ctx)
	defer stop()
	var answer []byte
	ended := make(chan struct{})
	args := []string{"test", "xctest", stage, "--minutes", strconv.Itoa(o.Minutes), "--test-hang", "0", "--max-iterations", "1"}
	go func() {
		defer close(ended)
		code, answer = env.Call(runCtx, device, args, env.Stderr)
	}()
	url := "http://127.0.0.1:" + strconv.Itoa(o.Port)
	readyCtx, cancel := context.WithTimeout(runCtx, env.ReadyWait)
	defer cancel()
	var status Status
	err = sampler.Wake(readyCtx, sampler.ForeignServer, env.Poll, func() <-chan struct{} { return ended },
		func(ctx context.Context) (bool, error) {
			select {
			case <-ended:
				return true, nil
			default:
			}
			got, statusErr := env.Status(ctx, url)
			status = got
			return statusErr == nil && got.Ready, nil
		})
	select {
	case <-ended:
		return testEnded(code, answer, false, ctx.Err() != nil)
	default:
	}
	if err != nil {
		stop()
		<-ended
		if ctx.Err() != nil {
			return testEnded(code, answer, false, true)
		}
		return 1, &Failure{Kind: "timeout", Code: 1, Message: "WebDriverAgent did not answer on " + url + " in " +
			env.ReadyWait.String() + "; the test's log is in its evidence folder"}
	}
	for _, port := range []int{o.Port, o.Port + mjpegOffset} {
		if owned := env.Owned(port); owned != nil {
			stop()
			<-ended
			return 2, &Failure{Kind: "permission", Code: 2, Message: owned.Error() + ": stopped without printing the capabilities"}
		}
	}
	printReady(env, &Ready{Event: "ready", WDAURL: url, MJPEGURL: "http://127.0.0.1:" + strconv.Itoa(o.Port+mjpegOffset),
		Device: device, BundleID: appID, Version: status.Version, Capabilities: Caps(url, status.Version)})
	<-ended
	return testEnded(code, answer, true, ctx.Err() != nil)
}

// deviceUp is a refusal when device is already listed and not ended: the run would take it down at its end.
func deviceUp(ctx context.Context, env *Env, device string) *Failure {
	code, answer := env.Call(ctx, device, []string{"device", "list"}, io.Discard)
	var reply struct {
		Devices []struct {
			Device string `json:"device"`
			State  string `json:"state"`
		} `json:"devices"`
	}
	if err := json.Unmarshal(answer, &reply); code != 0 || err != nil {
		return &Failure{Kind: "infra", Code: 1, Message: "cannot list your devices (device list exited " + strconv.Itoa(code) + ")"}
	}
	for _, d := range reply.Devices {
		if d.Device == device && d.State != "ended" && d.State != "failed" {
			return &Failure{Kind: "usage", Code: 2, Message: "the device " + device + " is up (" + d.State +
				"): pass --device with another name, or stop it first with frostline --device " + device + " down"}
		}
	}
	return nil
}

// settle stops the run's device and waits until nothing of it is left; "" when it is gone (or was already).
func settle(ctx context.Context, env *Env, device string) string {
	ctx, cancel := context.WithTimeout(ctx, 5*time.Minute) // ctx is without the run's cancel: the run's own is done by now
	defer cancel()
	code, answer := env.Call(ctx, device, []string{"down", "--wait"}, env.Stderr)
	var reply struct {
		Error   string `json:"error"`
		Message string `json:"message"`
	}
	if code == 0 || json.Unmarshal(answer, &reply) == nil && reply.Error == "no-session" {
		return ""
	}
	if reply.Message == "" {
		return "down --wait exited " + strconv.Itoa(code)
	}
	return reply.Message
}

// testEnded is the run's end: Ctrl-C after WebDriverAgent answered is a clean stop; anything else is the test's own answer.
func testEnded(code int, answer []byte, ready, interrupted bool) (int, *Failure) {
	if ready && interrupted {
		return 0, nil
	}
	var reply struct {
		Error   string `json:"error"`
		Message string `json:"message"`
	}
	_ = json.Unmarshal(answer, &reply)
	if reply.Message == "" {
		reply.Message = "the test ended (exit " + strconv.Itoa(code) + ")"
	}
	if reply.Error == "" {
		reply.Error = "test"
	}
	if !ready {
		reply.Message = "WebDriverAgent never answered: " + reply.Message
	}
	if code == 0 {
		code = 1 // the test never ends by itself: an end that is no stop is a failure
	}
	return code, &Failure{Kind: reply.Error, Message: reply.Message, Code: code}
}

func printReady(env *Env, r *Ready) {
	if env.JSON {
		data, _ := json.Marshal(r)
		_, _ = fmt.Fprintln(env.Stdout, string(data))
		return
	}
	caps, _ := json.MarshalIndent(r.Capabilities, "", "  ")
	_, _ = fmt.Fprintf(env.Stdout, "WebDriverAgent is ready on device %s (iOS %q): %s\n"+
		"App under test: %q; start it in the session with mobile: launchApp {\"bundleId\": %q}\n"+
		"MJPEG stream: %s\n"+
		"Appium capabilities:\n%s\n"+
		"Ctrl-C stops WebDriverAgent and the device.\n",
		r.Device, r.Version, r.WDAURL, r.BundleID, r.BundleID, r.MJPEGURL, caps)
}

// HTTPStatus is Env.Status over HTTP.
func HTTPStatus(ctx context.Context, url string) (Status, error) {
	ctx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, url+"/status", http.NoBody)
	if err != nil {
		return Status{}, err
	}
	response, err := http.DefaultClient.Do(request)
	if err != nil {
		return Status{}, err
	}
	defer func() { _ = response.Body.Close() }()
	var reply struct {
		Value struct {
			OS struct {
				Version string `json:"version"`
			} `json:"os"`
			Ready bool `json:"ready"`
		} `json:"value"`
	}
	if response.StatusCode != http.StatusOK {
		return Status{}, fmt.Errorf("/status: HTTP %d", response.StatusCode)
	}
	if err := json.NewDecoder(io.LimitReader(response.Body, 1<<20)).Decode(&reply); err != nil {
		return Status{}, err
	}
	return Status{Version: reply.Value.OS.Version, Ready: reply.Value.Ready}, nil
}

// PortFree is Env.Free: nothing listens on 127.0.0.1:port.
func PortFree(port int) bool {
	listener, err := (&net.ListenConfig{}).Listen(context.Background(), "tcp", "127.0.0.1:"+strconv.Itoa(port))
	if err != nil {
		return false
	}
	_ = listener.Close()
	return true
}
