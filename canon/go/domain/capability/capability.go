// Package capability names the iOS capabilities a test can need (push, storekit, keychain, ...) and says, for this kit, a launch's
// variant and this box, whether each is supported, partly supported or unsupported, and why. `doctor --requires` and
// `up --requires` answer from it, so a run that needs a capability Frostline lacks fails before it starts, with the reason.
//
// The catalog is this kit's: the core that answers is built with it. Each entry names the launchd services that provide it
// or that it lacks; capability_test.go checks those names against the kit's runtime record (canon/stack/runtimes) and the
// launcher's demand jobs, so a catalog that drifts from the runtime fails the build. The idea of naming features for a
// `doctor --requires` check comes from simslim; the catalog and its code are Frostline's.
//
// The package is pure: the caller reads the box facts (Box) and the launch's variant (Launch) and hands them over.
package capability

import (
	"fmt"
	"slices"
	"strings"

	"frostline/domain/nextstep"
)

// Status is how far this kit, launch and box provide a capability.
type Status string

// The three answers.
const (
	// Supported: it works as on a Mac simulator (Detail may add a note).
	Supported Status = "supported"
	// Partial: it works with limits; Detail says what is missing.
	Partial Status = "partial"
	// Unsupported: it does not work here; Detail says why.
	Unsupported Status = "unsupported"
)

// The box facts a capability can need (Box keys).
const (
	// FactXCTest: the user's Xcode XCTest files are on this box (they come from a Mac; the kit never ships them).
	FactXCTest = "xctest-files"
	// FactShaderTools: the LLVM 19 tools that compile Metal shader source at run time are installed.
	FactShaderTools = "shader-tools"
)

// Capability is one catalog entry.
type Capability struct {
	Name   string
	Title  string
	Status Status
	// Detail: for partial, what is missing; for unsupported, why; for supported, a note or "".
	Detail string
	// Step is what to do instead, or how to turn it on (the zero Step for none).
	Step nextstep.Step
	// Fact is the box fact it needs ("" for none).
	Fact string
	// NoVerb is the planned Frostline command whose absence is why it is unsupported ("" for none): the tests fail once the
	// catalog of commands has it, so the entry is revisited when it lands.
	NoVerb string
	// Services are the runtime's launchd services that provide it (checked against the kit's runtime by the tests).
	Services []string
	// Missing are the services it needs that this runtime does not host (checked absent by the tests).
	Missing []string
	// Off are the launch variant tokens that switch it off.
	Off []string
}

// catalog is every capability, sorted by name. Evidence: the launcher's comments (canon/stack/runner/launch.py, lab rounds
// named there), ALPHA-KNOWN-ISSUES.md and the runtime record's daemon lists.
var catalog = []Capability{ //nolint:gochecknoglobals // a fixed table
	{Name: "audio", Title: "Audio output", Status: Supported,
		Detail: "AudioQueue, AVAudioPlayer, AVPlayer and AVAudioEngine play into the device's audio server; there is no microphone input"},
	{Name: "background-tasks", Title: "Background tasks (BGTaskScheduler)", Status: Unsupported,
		Detail: "BGTaskScheduler takes no task in a simulator, on a Mac neither (BGTaskSchedulerErrorDomain 1), and no command runs one"},
	{Name: "background-transfers", Title: "Background URLSession transfers", Status: Supported,
		Services: []string{"com.apple.nsurlsessiond"}},
	{Name: "biometrics", Title: "Face ID (LocalAuthentication)", Status: Supported, Off: []string{"noappsvc", "noservices", "nosysd"},
		Detail: "an app that asks gets iOS's own sheet, and frostline device face-id enrolls a face and answers with it or another; an iPad " +
			"has Touch ID, and the same words answer it",
		Services: []string{"com.apple.CoreAuthentication.daemon"},
		Step:     nextstep.Help("device face-id").Hint("nobody is enrolled on a new device")},
	{Name: "bluetooth-le", Title: "Bluetooth LE (CoreBluetooth central)", Status: Supported, Off: []string{"nosysd"},
		Detail: "apps that are not Apple's scan, connect, read, write and subscribe to the virtual peripherals frostline device " +
			"bluetooth set makes, set again after each launch; no app-as-peripheral and no Bluetooth Classic",
		Step: nextstep.Help("device bluetooth").Hint("`device bluetooth set` takes the peripherals as JSON")},
	{Name: "calendar", Title: "Calendar and reminders (EventKit)", Status: Supported, Off: []string{"noappsvc", "nosysd"},
		Detail: "an app with access saves, finds and removes events and reminders; the prompt comes up as on an iPhone, and frostline device " +
			"privacy grants the access without it",
		Services: []string{"com.apple.calaccessd", "com.apple.remindd"}},
	{Name: "calls", Title: "Calls (CallKit)", Status: Partial, Off: []string{"noappsvc", "nosysd"},
		Detail:   "an app reports an incoming call and starts, mutes and ends an outgoing one; iOS shows no call screen, so nobody can answer there",
		Services: []string{"com.apple.telephonyutilities.callservicesd"}},
	{Name: "camera", Title: "Camera (AVFoundation capture)", Status: Supported,
		Detail: "a back and a front camera in apps that are not Apple's, once frostline device camera set shows one a picture, a video, " +
			"a QR code the app's scanner reads, or a test pattern; a camera screen opened before the set sees it when the app opens it again",
		Step: nextstep.Help("device camera").Hint("`device camera set` shows a picture or a video, or a QR code of the text after --code")},
	{Name: "contacts", Title: "Contacts (CNContactStore)", Status: Supported,
		Detail:   "an app with contacts access saves and reads contacts; frostline device privacy grants the access",
		Services: []string{"com.apple.contactsd"}},
	{Name: "contacts-seeding", Title: "Contacts seeding", Status: Supported,
		Detail:   "frostline device media add people.vcf adds vCard contacts to the device's contacts, as simctl addmedia does",
		Services: []string{"com.apple.contactsd"}},
	{Name: "deep-links", Title: "Custom URL schemes", Status: Supported,
		Detail: "frostline device open-url opens a scheme the app registers"},
	{Name: "files", Title: "Document picker and Files", Status: Supported,
		Services: []string{"com.apple.FileProvider", "com.apple.FileCoordination"}},
	{Name: "files-recents", Title: "Files Recents and Favorites", Status: Supported, Services: []string{"com.apple.searchd"}},
	{Name: "game-center", Title: "Game Center (GameKit)", Status: Partial, Off: []string{"noappsvc", "nosysd"},
		Detail:   "the service answers; nobody is signed in, so what belongs to a player ends with GKErrorDomain 6",
		Services: []string{"com.apple.gamed"}},
	{Name: "health", Title: "Health (HealthKit)", Status: Supported, Off: []string{"noappsvc", "nosysd"},
		Detail:   "an app asks with Health's own sheet, reads and saves; the device has no data of its own",
		Services: []string{"com.apple.healthd"}},
	{Name: "keyboard", Title: "System keyboard", Status: Supported, Services: []string{"com.apple.TextInput.kbd"},
		Off: []string{"nokbd", "noservices"}},
	{Name: "keyboard-extensions", Title: "Third-party keyboards", Status: Supported,
		Detail: "frostline device keyboard add enables a keyboard extension of an app this session ran, and the globe key " +
			"switches to it. A keyboard of a separate keyboard app is not on the device: relaunch --app takes only new builds " +
			"of the session's own app",
		Step: nextstep.Frostline("device", "keyboard", "list").Hint("the keyboards there are")},
	{Name: "keychain", Title: "Keychain", Status: Supported, Services: []string{"com.apple.securityd"}, Off: []string{"nosecd"},
		Detail: "kept with the app's data; up --clear-state erases it unless --keep-keychain"},
	{Name: "live-activities", Title: "Live Activities (ActivityKit)", Status: Supported,
		Services: []string{"com.apple.liveactivitiesd", "com.apple.chronod"}, Off: []string{"noliveact"}},
	{Name: "local-notifications", Title: "Local notifications", Status: Supported,
		Detail:   "authorization prompts, banners and responses",
		Services: []string{"com.apple.usernotificationsd"}},
	{Name: "location", Title: "Location (CoreLocation)", Status: Supported,
		Detail: "a fresh device reports no location, as on a Mac; frostline device location set|route|clear changes it on a " +
			"running device. The system's location button is drawn and its action runs, but a tap gives the app no right to the " +
			"location yet: frostline device privacy grant APP location does",
		Step:     nextstep.Help("device location").Hint("`device location set` places a running device, and `up` takes --location for a new one"),
		Services: []string{"com.apple.locationd", "com.apple.nanoregistryd", "com.apple.systemstatusd"}},
	{Name: "maps", Title: "Maps (MapKit)", Status: Supported,
		Detail: "a region's first look shows the loading grid for a few seconds while its map data downloads; an app also gets " +
			"pictures of maps (MKMapSnapshotter)",
		Services: []string{"com.apple.geod"}},
	{Name: "metal", Title: "Metal, SceneKit and SpriteKit drawing", Status: Partial,
		Detail: "drawn on the CPU: heavy 3D scenes are slow, some shader features are missing (some Bevy scenes; " +
			"React Native Skia on Graphite draws blank), and video inside a Metal scene can stall at the 3x screen",
		Step: nextstep.Words("start the app with --scale 1 for video in a Metal scene; Skia's Ganesh renderer draws"), Off: []string{"noindiummetal"}},
	{Name: "metal-runtime-shaders", Title: "Metal shaders compiled at run time", Status: Supported,
		Detail: "apps that compile Metal shader source while running (React Native Skia, MapLibre)", Fact: FactShaderTools,
		Off: []string{"noindiummetal"}},
	{Name: "motion", Title: "Motion sensors (Core Motion)", Status: Supported,
		Detail: "accelerometer, gyro, magnetometer and device motion in apps that are not Apple's: face up and still until " +
			"frostline device motion set moves the device",
		Step: nextstep.Frostline("device", "motion", "set", "--attitude", "0,90,0").Hint("--attitude is how the device is held")},
	{Name: "pasteboard", Title: "Copy and paste", Status: Supported, Services: []string{"com.apple.pasteboard.pasted"},
		Off: []string{"nopaste", "noservices"}},
	{Name: "photo-library", Title: "Photo library (PhotoKit)", Status: Supported,
		Detail: "an app with photos access saves photos and videos to the library and reads them back; frostline device privacy grants " +
			"the access. The system's photo picker needs none",
		Services: []string{"com.apple.assetsd"}},
	{Name: "photo-seeding", Title: "Photo library seeding", Status: Supported,
		Detail:   "frostline device media add photo.jpg clip.mov adds photos and videos to the library, as simctl addmedia does",
		Services: []string{"com.apple.assetsd"}},
	{Name: "privacy-prompts", Title: "Privacy permission prompts (TCC)", Status: Supported, Services: []string{"com.apple.tccd"},
		Detail: "frostline up APP --auto-allow-alerts accepts them; frostline device privacy grant|revoke|reset APP SERVICE sets one " +
			"without a prompt, the location too"},
	{Name: "push", Title: "Remote push notifications (APNs)", Status: Partial,
		Detail: "frostline device push delivers a simulated payload to the app that is up (willPresent, the banner, a tap's " +
			"didReceive, a content-available push's background fetch); nothing contacts APNs (apsd is not hosted), and a " +
			"notification service extension is not run",
		Step: nextstep.Help("device push").Hint("`device push` takes the app's bundle id and a file with the payload")},
	{Name: "safari-view", Title: "SFSafariViewController and ASWebAuthenticationSession", Status: Supported,
		Services: []string{"com.apple.uikit.viewservice.SafariViewService"}, Off: []string{"nowebkit"}},
	{Name: "secure-enclave", Title: "Keys in the Secure Enclave (CryptoKit, Security)", Status: Supported, Off: []string{"noappsvc", "nosysd"},
		Detail:   "keys are made, sign and never leave it, in software as in Apple's simulator",
		Services: []string{"com.apple.ctkd"}},
	{Name: "share-sheet", Title: "Share sheet", Status: Supported,
		Services: []string{"com.apple.sharingd", "com.apple.sharing.sharesheet"}, Off: []string{"noservices", "noshare"}},
	{Name: "sign-in", Title: "Sign in with Apple, passkeys and saved passwords", Status: Partial, Off: []string{"noappsvc", "nosysd"},
		Detail: "iOS's own service answers; nobody is signed in to iCloud on the device, so a request ends with AuthorizationError 1000 or 1004",
		Services: []string{
			"com.apple.accountsd", "com.apple.akd", "com.apple.AuthenticationServicesCore.AuthenticationServicesAgent",
		}},
	{Name: "spoken-text", Title: "Spoken text (AVSpeechSynthesizer)", Status: Supported,
		Detail:   "the runtime's built-in voices turn an app's text into sound",
		Services: []string{"com.apple.accessibility.axassetsd"}},
	{Name: "storekit", Title: "In-app purchase (StoreKit)", Status: Partial, Off: []string{"noappsvc", "nosysd"},
		Detail: "the App Store's sandbox answers product requests, so the device needs the internet; nobody is signed in, so nothing can be " +
			"bought, and there is no StoreKit test configuration (.storekit file)",
		Services: []string{"com.apple.storekitd", "com.apple.appstored"}},
	{Name: "thumbnails", Title: "Thumbnails of files (QuickLookThumbnailing)", Status: Supported,
		Detail:   "the runtime's own makers: pictures, PDF and text",
		Services: []string{"com.apple.quicklook.ThumbnailsAgent"}},
	{Name: "translation", Title: "Translation", Status: Partial, Off: []string{"noappsvc", "nosysd"},
		Detail:   "an app learns which languages there are; none is on the device, so nothing is translated, as in Apple's simulator",
		Services: []string{"com.apple.translationd"}},
	{Name: "universal-links", Title: "Universal links", Status: Partial,
		Detail: "no apple-app-site-association fetch: Frostline trusts the app's own applinks: entitlement without fetching the site file",
		Step: nextstep.Help("device open-url").Hint("`device open-url` opens an https link in the app that claims its host, with " +
			"--no-universal in Safari")},
	{Name: "webgl", Title: "WebGL in web views", Status: Partial, Off: []string{"nowebgl"},
		Detail: "off until the app first asks for it; drawn on the CPU; HDR environment maps draw black; test xctest refuses it",
		Step:   nextstep.Words("start the app with --variant webgl to turn it on from the first launch")},
	{Name: "webkit", Title: "Web views (WKWebView)", Status: Supported, Off: []string{"nowebkit"}},
	{Name: "xctest", Title: "XCTest and XCUITest bundles", Status: Supported, Fact: FactXCTest,
		Detail: "frostline test xctest runs them"},
}

// Fact is one box fact as the host read it.
type Fact struct {
	// Saw is what the host found when not OK (or why it could not tell); Step how to provide it, or Fix in words.
	Saw, Fix string
	Step     nextstep.Step
	// Known is false when the host could not tell; OK when the fact holds.
	Known, OK bool
}

// Box is this box's facts, by name (FactXCTest, ...). A missing fact counts as one the host could not tell.
type Box map[string]Fact

// Result is one requested capability's answer.
type Result struct {
	Name   string `json:"name"`
	Title  string `json:"title"`
	Status Status `json:"status"`
	Detail string `json:"detail,omitempty"`
	nextstep.Said
}

// Report answers a list of required capabilities: OK when none is unsupported.
type Report struct {
	Results     []Result `json:"capabilities"`
	Unsupported []string `json:"unsupported"`
	OK          bool     `json:"ok"`
}

// Names are the catalog's names, sorted.
func Names() []string {
	out := make([]string, len(catalog))
	for i := range catalog {
		out[i] = catalog[i].Name
	}
	return out
}

// Catalog is a copy of every entry, sorted by name.
func Catalog() []Capability { return slices.Clone(catalog) }

// UnknownError is a requested name the catalog does not have.
type UnknownError struct{ Names []string }

func (e *UnknownError) Error() string {
	return fmt.Sprintf("unknown capability %s; known: %s", strings.Join(e.Names, ", "), strings.Join(Names(), ", "))
}

// Parse reads a comma-separated list of names (spaces around a name are ignored, a repeat is dropped) in the order given. An
// empty list, or a name the catalog lacks, is an error; an unknown name is an *UnknownError.
func Parse(list string) ([]string, error) {
	var names, unknown []string
	for word := range strings.SplitSeq(list, ",") {
		name := strings.ToLower(strings.TrimSpace(word))
		if name == "" || slices.Contains(names, name) || slices.Contains(unknown, name) {
			continue
		}
		if _, ok := find(name); !ok {
			unknown = append(unknown, name)
			continue
		}
		names = append(names, name)
	}
	if len(unknown) > 0 {
		return nil, &UnknownError{Names: unknown}
	}
	if len(names) == 0 {
		return nil, fmt.Errorf("name at least one capability; known: %s", strings.Join(Names(), ", "))
	}
	return names, nil
}

func find(name string) (Capability, bool) {
	i, ok := slices.BinarySearchFunc(catalog, name, func(c Capability, n string) int { return strings.Compare(c.Name, n) })
	if !ok {
		return Capability{}, false
	}
	return catalog[i], true
}

// Launch is the variant a launch runs with: the tokens its --variant gives, and those its app's saved recipe replays (an up
// without --variant or --no-recipe replays the variant of the app's last launch that worked).
type Launch struct {
	// Device is the device of the call, which each answer's next step names ("" when the call names none).
	Device  string
	Variant []string
	Recipe  []string
}

// Check answers each name (from Parse) for this launch on a box with these facts. A name the catalog lacks (Parse refuses it)
// is unsupported.
func Check(names []string, launch Launch, box Box) Report {
	rep := Report{Results: make([]Result, 0, len(names)), Unsupported: []string{}, OK: true}
	for _, name := range names {
		r := Result{Name: name, Title: name, Status: Unsupported, Detail: "not a capability this kit knows"}
		if c, ok := find(name); ok {
			r = answer(&c, launch, box)
		}
		if r.Status == Unsupported {
			rep.Unsupported = append(rep.Unsupported, r.Name)
			rep.OK = false
		}
		rep.Results = append(rep.Results, r)
	}
	return rep
}

func answer(c *Capability, launch Launch, box Box) Result {
	r := Result{Name: c.Name, Title: c.Title, Status: c.Status, Detail: c.Detail, Said: c.Step.Said(launch.Device)}
	if c.Status == Unsupported {
		return r
	}
	for _, off := range c.Off {
		switch {
		case slices.Contains(launch.Variant, off):
			r.Status, r.Detail = Unsupported, "switched off by the launch's --variant "+off
			r.Said = nextstep.Words("launch without " + off).Said("")
			return r
		case slices.Contains(launch.Recipe, off):
			r.Status, r.Detail = Unsupported, "switched off by "+off+" in the app's saved variant, which this up replays"
			r.Said = nextstep.Words("add --no-recipe, or give a --variant without " + off).Said("")
			return r
		}
	}
	if c.Fact == "" {
		return r
	}
	switch f, ok := box[c.Fact]; {
	case !ok || !f.Known:
		r.Status = Partial
		r.Detail = "this box could not be checked for it"
		if ok && f.Saw != "" {
			r.Detail += " (" + f.Saw + ")"
		}
		r.Said = nextstep.Frostline("doctor").Hint("it checks this box").Said("")
	case !f.OK:
		r.Status, r.Detail, r.Said = Unsupported, f.Saw, f.Step.Said(launch.Device)
		if f.Step.IsZero() {
			r.Said = nextstep.Words(f.Fix).Said("")
		}
	}
	return r
}

// Lines is the human answer: one line per capability (its mark, name and status, then the detail), what to do under a line
// that is not supported, and a verdict. marks maps each Status to its mark.
func Lines(rep *Report, marks map[Status]string) []string {
	width := 0
	for _, r := range rep.Results {
		width = max(width, len(r.Name))
	}
	lines := make([]string, 0, 2*len(rep.Results)+2)
	for _, r := range rep.Results {
		line := fmt.Sprintf("%s %-*s  %s", marks[r.Status], width, r.Name, r.Status)
		if r.Detail != "" {
			line += ": " + r.Detail
		}
		lines = append(lines, line)
		if r.Status != Supported {
			for _, line := range r.Lines() {
				lines = append(lines, strings.Repeat(" ", width+2)+line)
			}
		}
	}
	lines = append(lines, "")
	switch {
	case !rep.OK:
		lines = append(lines, marks[Unsupported]+" Not available here: "+strings.Join(rep.Unsupported, ", ")+".")
	case slices.ContainsFunc(rep.Results, func(r Result) bool { return r.Status == Partial }):
		lines = append(lines, marks[Partial]+" Available, with the limits above.")
	default:
		lines = append(lines, marks[Supported]+" All available.")
	}
	return lines
}
