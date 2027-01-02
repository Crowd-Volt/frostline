package callerio

import (
	"context"
	"encoding/json"
	"encoding/xml"
	"errors"
	"fmt"
	"io"
	"math"
	"strconv"
	"strings"
	"time"

	"frostline/schema"
)

// `device location route trip.gpx`: the front reads the caller's file and sends its points, as if they had been typed. A route of the box takes
// 100 points, a recorded track has thousands: those that carry its shape are kept.

const (
	routeFileBytes  = 64 << 20
	routeFilePoints = 100 // what `device location route` takes
	metresPerDegree = 111_195.0
)

type gpxPoint struct {
	at       time.Time // zero without a time
	lat, lon float64
}

// routeFile puts the points of a .gpx file in the place of its name, and the track's own average speed where none was asked for.
func routeFile(ctx context.Context, args schema.RawArgs) error {
	var change, name string
	_, _ = json.Unmarshal(args["change"], &change), json.Unmarshal(args["points"], &name)
	if change != "route" || !strings.HasSuffix(strings.ToLower(name), ".gpx") {
		return nil
	}
	file, err := OpenFile(ctx, name)
	if err != nil {
		for inner := errors.Unwrap(err); inner != nil; inner = errors.Unwrap(err) {
			err = inner // the reason alone: the path is said once
		}
		return &InputRefusal{Message: fmt.Sprintf("cannot read the route %s: %v", name, err)}
	}
	defer func() { _ = file.Close() }()
	track, err := readGPX(io.LimitReader(file, routeFileBytes))
	if err != nil {
		return &InputRefusal{Message: fmt.Sprintf("%s is not a route: %v", name, err)}
	}
	var metres float64
	for i := 1; i < len(track); i++ {
		metres += math.Hypot(apart(track[i-1], track[i]))
	}
	if took := track[len(track)-1].at.Sub(track[0].at).Seconds(); len(args["speed"]) == 0 || string(args["speed"]) == "null" {
		if !track[0].at.IsZero() && !track[len(track)-1].at.IsZero() && took > 0 && metres/took >= 0.1 && metres/took <= 1000 {
			args["speed"] = json.RawMessage(strconv.FormatFloat(metres/took, 'f', 2, 64))
		}
	}
	words := make([]string, 0, routeFilePoints)
	for _, p := range shape(track, routeFilePoints) {
		words = append(words, strconv.FormatFloat(p.lat, 'f', 6, 64)+","+strconv.FormatFloat(p.lon, 'f', 6, 64))
	}
	args["points"], err = json.Marshal(strings.Join(words, " "))
	return err //nolint:wrapcheck // a string always encodes
}

// readGPX reads the track of a GPX file, or its planned route, or its waypoints in order (Xcode's own location files have only those).
func readGPX(from io.Reader) ([]gpxPoint, error) {
	kinds, last := map[string][]gpxPoint{}, map[string]gpxPoint{}
	decoder := xml.NewDecoder(from)
	for {
		token, err := decoder.Token()
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			return nil, err //nolint:wrapcheck // the decoder's words name the line
		}
		start, ok := token.(xml.StartElement)
		if !ok || start.Name.Local != "trkpt" && start.Name.Local != "rtept" && start.Name.Local != "wpt" {
			continue
		}
		var point struct {
			Time string  `xml:"time"`
			Lat  float64 `xml:"lat,attr"`
			Lon  float64 `xml:"lon,attr"`
		}
		if err := decoder.DecodeElement(&point, &start); err != nil {
			return nil, err //nolint:wrapcheck // the decoder's words name the line
		}
		if !(math.Abs(point.Lat) <= 90 && math.Abs(point.Lon) <= 180) {
			return nil, fmt.Errorf("a point lies at %v,%v", point.Lat, point.Lon) //nolint:err113 // the sentence is the answer
		}
		at, _ := time.Parse(time.RFC3339, strings.TrimSpace(point.Time))
		next := gpxPoint{at: at, lat: point.Lat, lon: point.Lon}
		if before, ok := last[start.Name.Local]; !ok || before.lat != next.lat || before.lon != next.lon {
			kinds[start.Name.Local] = append(kinds[start.Name.Local], next)
		}
		last[start.Name.Local] = next
	}
	for _, kind := range []string{"trkpt", "rtept", "wpt"} {
		if len(kinds[kind]) >= 2 {
			return kinds[kind], nil
		}
	}
	return nil, errors.New("it has no track, route or waypoints with two places") //nolint:err113 // the sentence is the answer
}

// apart is the way from a to b in metres, east and north: good to a few metres in a hundred kilometres.
func apart(a, b gpxPoint) (x, y float64) {
	lon := math.Remainder(b.lon-a.lon, 360)
	return lon * metresPerDegree * math.Cos((a.lat+b.lat)/2*math.Pi/180), (b.lat - a.lat) * metresPerDegree
}

// shape keeps at most most points: the ends, then again and again the one that lies farthest from the line between its kept neighbours.
func shape(track []gpxPoint, most int) []gpxPoint {
	if len(track) <= most {
		return track
	}
	type part struct {
		from, to, top int
		off           float64
	}
	look := func(from, to int) part {
		p := part{from: from, to: to, top: from}
		lx, ly := apart(track[from], track[to])
		long := lx*lx + ly*ly
		for i := from + 1; i < to; i++ {
			x, y := apart(track[from], track[i])
			along := 0.0
			if long > 0 {
				along = min(max((x*lx+y*ly)/long, 0), 1)
			}
			if off := math.Hypot(x-along*lx, y-along*ly); off > p.off {
				p.top, p.off = i, off
			}
		}
		return p
	}
	parts := []part{look(0, len(track)-1)}
	for len(parts) < most-1 {
		far := 0
		for i := range parts {
			if parts[i].off > parts[far].off {
				far = i
			}
		}
		p := parts[far]
		if p.off == 0 {
			break // what is left out lies on the lines
		}
		parts = append(parts[:far], append([]part{look(p.from, p.top), look(p.top, p.to)}, parts[far+1:]...)...)
	}
	out := make([]gpxPoint, 0, len(parts)+1)
	for _, p := range parts {
		out = append(out, track[p.from])
	}
	return append(out, track[len(track)-1])
}
