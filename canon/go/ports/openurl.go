package ports

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"time"

	"frostline/domain/lifecycle"
	"frostline/domain/model"
)

// URLSession is what the session record says of the app a link is opened in.
type URLSession struct {
	ID string
	// Name is the app's name for a sentence ("the app" when the record has none), Run its run's record.
	Name, Run string
	BundleID  string
	// Variant is the launch's variant, "+"-joined: whose localhost the launch has (lifecycle.LocalhostWord).
	Variant string
	// DeviceType is the id of the device profile the launch runs, from the host's session record (the variant's devicetype.<id>,
	// else its device_type): never the run's result.json or frames, which the device can rewrite.
	DeviceType string
	// Posture asks how a phone with two screens is folded now: closed, half or open, "" for every other device. The guest can write it.
	Posture func(ctx context.Context) string
	// Schemes are the custom URL schemes the installed app registers, lower case.
	Schemes []string
	// Lineage are the ids of the launches this one took the place of (a relaunch's restart, an earlier switch to Safari).
	Lineage []string
	// WebPages says that the launch has what WebKit needs to load a page: without it Safari opens and every page stays blank.
	WebPages bool
	// UnderTest says that a UI test runs on the device: the session's own app is then the test's runner, not the app it tests.
	UnderTest bool
}

// Presented is the display's last presentation: how many frames it has presented and when.
type Presented struct {
	// AtNS is the display record's own time of the last presentation, in the device's monotonic nanoseconds.
	AtNS  int64
	Count uint64
}

// PushState is the display host's answer to a Push: what its notification engine did with the request.
type PushState struct {
	// Outcome is one word: "offered" (the app is in front: its delegate's willPresent decides the banner), "banner" (shown),
	// "not-authorized" (dropped: the app has no notification permission), "silent" (nothing to show: a content-available push,
	// not delivered), "rejected", "malformed", "not-running", "unsupported", "no-engine" or "failed". It is the device's own
	// report (code in the device can forge it): a test asserts what the app then shows, not only this.
	Outcome string
	// ID is the notification request's identifier ("" when none was made).
	ID string
	// Fetch is what the host did with an aps.content-available push: "sent" (UIKit's remote-notification action went to the
	// app, whose delegate's didReceiveRemoteNotification:fetchCompletionHandler: runs), "-" (not content-available),
	// "not-running", "unsupported" or "failed"; "" from a display host that predates it.
	Fetch string
	// FetchResult is the host's report of a sent fetch, when it came within the wait: "answered" (the app called its
	// completion handler), "refused" (UIKit answered with an error) or "timeout" (the host's own 30 s bound). Which
	// UIBackgroundFetchResult the app passed is not in it: the runtime's response does not carry it.
	FetchResult string
	// FetchMS is how long the app took to answer, as the host measured.
	FetchMS       int64
	Foreground    bool
	FetchAnswered bool
}

// Coordinate is one point on the earth, in degrees.
type Coordinate struct{ Latitude, Longitude float64 }

// LocationRoutePointsMax is the most points a route carries (the display host's CV_LOCATION_POINTS): 40 minutes at one a
// second, inside one guest publish.
const LocationRoutePointsMax = 2401

// BluetoothState is the device's Bluetooth radio as its stand-in reports it (`device bluetooth`, runtime/linux-bluetooth). Every
// field is the guest's own report.
type BluetoothState struct {
	// Outcome answers the request: "done", "malformed", "bad-peripheral", "no-peripheral" or "no-characteristic".
	Outcome string
	// Radio is "on", "off" or "none" (no radio: managers read unsupported).
	Radio string
	// Counts of what apps do: managers checked in, scanning, connections, subscriptions, then totals since the stand-in started.
	Peripherals, Clients, Scanning, Connected, Subscribed, Discovered, Reads, Writes, Notifies int
	// Answered is false when no stand-in answered: no app has made a Bluetooth manager yet, so none is running. A radio request
	// stays in the device and the stand-in reads it when an app starts it.
	Answered bool
}

// LocationState is the display host's answer to a Location request.
type LocationState struct {
	// Outcome is one word: "done", "no-locationd" (no location service is hosted on the device) or "malformed". It is the device's
	// own report.
	Outcome string
	// Points is how many points the host took.
	Points int
}

// PostureState is the display host's answer to a Posture request: how many app scenes it has, how many it sent to the screen, how many
// apps took it and how many refused, whether the picture that leaves the phone is that screen's, how long all of it took, and how the app
// stands on that screen now (a screen that lies in the phone on its side shows an upright app turned). Error is
// one word when something is missing: "no-answer" (an app did not say it is there in time), "malformed" or "regions" (the host does not
// read the request). It is the device's own report.
type PostureState struct {
	Error                         string
	Scenes, Sent, Applied, Failed int
	Took                          time.Duration
	Orientation                   model.Orientation
	Shown                         bool
}

// PrivacyState is the display host's answer to a Privacy request.
type PrivacyState struct {
	// Outcome is one word: "done" (every service was set), "not-running" (no app of that bundle runs on the device), "no-tcc"
	// (no TCC service runs on the device), "no-engine" (the notification settings are not hosted), "unsupported" (no settings
	// call for it), "failed" or "malformed". It is the device's own report.
	Outcome string
	// Service is the service that did not take the change ("" when all did).
	Service string
}

// FaceState is the display host's answer to a Face request. It is the device's own report.
type FaceState struct {
	// Outcome is one word: "done", "not-asked" (match and no-match: Face ID's sheet is not up, so no face was shown), "failed" or
	// "malformed".
	Outcome string
	// Enrolled says that a face is enrolled, Asking that Face ID's sheet is up.
	Enrolled, Asking bool
}

// AddMedia's refusals before anything is written: the core's other media calls hold as many bytes as it takes at once, the
// device's file system has no room for the files and their import, or an app in the device keeps the inbox from being cleared.
var (
	ErrMediaBusy      = errors.New("other media calls, or an app's held files, use the core's media bytes")
	ErrMediaNoRoom    = errors.New("the device has no room for the files")
	ErrMediaInboxHeld = errors.New("an app in the device holds the media inbox")
)

// MediaFile is one file for AddMedia, its type already checked from its bytes.
type MediaFile struct {
	Body io.Reader
	// Ext is the type's name in the import helper's inbox: jpg, png, gif, heic, mov, mp4 or vcf.
	Ext string
	// Size is the file's size: exactly this many bytes of Body are written.
	Size int64
}

// MediaState is the import helper's answer to AddMedia.
type MediaState struct {
	// Outcome is one word: "done" (every file went in), "partial", "failed", "malformed" or "no-helper" (this launch hosts
	// neither the photo library nor contacts). It is the device's own report: a test asserts what the app then shows.
	Outcome string
	// Photos, Videos and Contacts are how many went in; Failed is how many files did not.
	Photos, Videos, Contacts, Failed int
}

// URLDevice is one device as `open-url` and `net probe` use it, opened for one call: the app's observer for the commands it
// takes, the display for the frame that follows, the session's record for what the app is.
type URLDevice interface {
	// TimeScale is how many times longer than the app's own time a host second lasts (1: real time).
	TimeScale() int64
	// Session is the record of the app that is up.
	Session() URLSession
	// Ask sends one text command to the app's observer and returns its answer; forget removes the command and its answer once
	// read. A command that goes unanswered is a *ReadError.
	Ask(ctx context.Context, verb, argument string, wait time.Duration, forget bool) (json.RawMessage, error)
	// SetForeground asks the display host to send the app to the background or bring it back (Observer.SetForeground).
	SetForeground(ctx context.Context, foreground bool, wait time.Duration) (SceneState, error)
	// Scene is Observer.Scene.
	Scene(ctx context.Context) SceneHold
	// MarkLocked records `device lock` on the app's current background request; shown says the app was in the foreground
	// before the lock, so `device unlock` brings it back. An app that is not in the background by a request the host carried
	// out is an error.
	MarkLocked(ctx context.Context, shown bool) error
	// ClearLock removes the lock record and says whether the app was in the foreground before the lock (false when none).
	ClearLock(ctx context.Context) (shown bool, err error)
	// Push hands the display host one simulated remote notification for bundle (`device push`): payload is the APNs JSON
	// object, already checked. A host that does not answer within wait is a *ReadError. When the host sent a background
	// fetch, Push waits up to fetchWait more for the app's answer; none by then is FetchAnswered false, not an error.
	Push(ctx context.Context, bundle string, payload []byte, wait, fetchWait time.Duration) (PushState, error)
	// Privacy asks the display host to grant, revoke or reset one privacy service of bundle (`device privacy`): action and
	// service are words the core checked. A host that does not answer within wait is a *ReadError.
	Privacy(ctx context.Context, action, bundle, service string, wait time.Duration) (PrivacyState, error)
	// Face tells the display host who stands in front of the device (`device face-id`): "enroll", "unenroll", "match", "no-match", or
	// "status", which changes nothing. "match" and "no-match" wait up to asked for Face ID's sheet, and a match for its end. A host that
	// does not answer within wait is a *ReadError.
	Face(ctx context.Context, word string, asked, wait time.Duration) (FaceState, error)
	// Location sets the device's simulated location (`device location`): "set" one point, "route" the points one every apart
	// (already spaced by the core), or "clear" with none. A host that does not answer within wait is a *ReadError.
	Location(ctx context.Context, change string, points []Coordinate, every, wait time.Duration) (LocationState, error)
	// ContinueActivity asks the display host to hand bundle's scene a browsing-web user activity for link, as a device does for a
	// universal link (`device open-url`). A host that does not answer within wait is a *ReadError.
	ContinueActivity(ctx context.Context, bundle, link string, wait time.Duration) (ActivityState, error)
	// Posture has the display host fold a phone with two screens (`device posture`): the app's scenes go to the screen the posture
	// lights, and the host answers when they are there. A host that does not answer within wait is a *ReadError.
	Posture(ctx context.Context, posture lifecycle.Posture, wait time.Duration) (PostureState, error)
	// AddMedia puts files into the device's photo library and contacts (`device media add`): it writes them to the import
	// helper's inbox, waits up to wait for its answer, and removes the inbox. A helper that does not answer is a *ReadError.
	AddMedia(ctx context.Context, files []MediaFile, wait time.Duration) (MediaState, error)
	// SetCamera turns on the app's camera (`device camera set`) with the observer command "sensor-camera set CODE PICTURE": code
	// is the code's text in hex or "-"; picture, when given, is written to the camera inbox for the observer to read at the
	// command and removed after, answered or not. The answer is Ask's.
	SetCamera(ctx context.Context, code string, picture *MediaFile, wait time.Duration) (json.RawMessage, error)
	// Bluetooth hands the device's Bluetooth stand-in one request (`device bluetooth`): change "set" (body: the peripherals as a
	// JSON array), "on", "off" or "clear" is the radio, kept in the device; "notify" sends body (one "<name hex> <characteristic>
	// <value hex>" line) to the apps subscribed; "status" reads the last answer. A request no stand-in answers within wait is
	// Answered false, not an error.
	Bluetooth(ctx context.Context, change string, body []byte, wait time.Duration) (BluetoothState, error)
	// NetBook is the fakes' file in the device's folder (`net fake`, netcalls.Book), nil when nobody asked for calls or fakes yet;
	// SetNetBook puts another in its place, for the app's observer to read at the next "net-load" and at the app's next start.
	// Code in the device can write both files.
	NetBook(ctx context.Context) ([]byte, error)
	SetNetBook(ctx context.Context, book []byte) error
	// NetHits is how many calls met each fake, by its number, as the observer counts them.
	NetHits(ctx context.Context) ([]uint32, error)
	// RetargetInput points the device's input at the window context the app draws in now: UIKit makes a new one when the app
	// returns to the foreground, and input plans name the context they go to.
	RetargetInput(ctx context.Context, context uint32) error
	// Presented is the display's last presentation, false when there is no record yet.
	Presented(ctx context.Context) (Presented, bool)
	// AwaitPresent returns when the display presented after count, or when wait has passed (a timeout is not an error).
	AwaitPresent(ctx context.Context, after uint64, wait time.Duration) error
	// PNG captures one frame upright, as a PNG.
	PNG(ctx context.Context) ([]byte, error)
	// ObservedOrigin says the app's JS console log, as the observer wrote it, holds an http-origin record of this origin
	// (scheme://host[:port]).
	ObservedOrigin(ctx context.Context, origin string) bool
	// AppExited says the app of the session has exited, with the supervisor's record of it (empty when there is none):
	// observe.ReadAppEnd says who ended it.
	AppExited(ctx context.Context) (exited bool, record []byte)
	// Check says the session is still the one the device was opened on.
	Check(ctx context.Context) error
	Close()
}

// URLOpener opens the device of a call (empty: the caller's default).
type URLOpener func(ctx context.Context, device model.DeviceID) (URLDevice, error)

// NetWaiting keeps the fakes that were asked for while a device had no app up (`net fake` before `up`): one file per device name on
// the host. The next `up` of that name takes the file with it (frostline_core.py _net_fakes_waiting).
type NetWaiting interface {
	// Read is the device's file, nil when it has none.
	Read(ctx context.Context, device model.DeviceID) ([]byte, error)
	// Write puts book in its place; nil removes it.
	Write(ctx context.Context, device model.DeviceID, book []byte) error
}

// ProbeFacts are the host's two files a `net probe` is judged by.
type ProbeFacts interface {
	// AdminOrigins is the origins the box administrator listed in /etc/frostline/probe-origins; none when the file is missing or
	// is not a root-owned file in a root-owned folder that nobody else can write.
	AdminOrigins(ctx context.Context) map[string]struct{}
	// OwnTailnet is this box's own tailnet addresses. An error means they cannot be read, and then no probe runs.
	OwnTailnet(ctx context.Context) ([]string, error)
}

// ActivityState is the display host's answer to a ContinueActivity request.
type ActivityState struct {
	// Outcome is one word: "sent" (the app's scene was handed the activity), "not-running" (no app of that bundle runs on the
	// device), "unsupported" (the runtime has no activity-continuation action), "failed" or "malformed". It is the device's own
	// report: a test asserts what the app then shows, not only this.
	Outcome string
}

// AppClaims keeps the universal-link domains each installed app's observer reported, so `device open-url` can tell which app a
// link opens in when more than one claims its host. A row is the app's claim about itself, already checked for shape.
type AppClaims interface {
	// Record keeps the entries the app of bundle reported, over what it had.
	Record(ctx context.Context, bundle string, entries []string) error
	// Installed is every app of the registry by bundle id: when it was filed, and the entries it reported since (nil: none since
	// it was filed, so its claim is not known).
	Installed(ctx context.Context) ([]InstalledClaim, error)
}

// InstalledClaim is one registry app's recorded universal-link entries.
type InstalledClaim struct {
	Installed time.Time
	Bundle    string
	Entries   []string
}
