package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/base64"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"image"
	"image/color"
	"image/draw"
	"image/jpeg"
	"io"
	"math/rand/v2"
	"net"
	"net/http"
	"slices"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

const token = "a-token-of-a-page" //nolint:gosec // the stand-in server's

// canvas is a stand-in canvas server: one stream of pictures, and the inputs it was given.
type canvas struct {
	t        *testing.T
	pictures chan []byte
	framed   chan framedPicture // a picture with what its record says of when it was rendered
	lines    chan string        // records without a picture
	revoke   chan struct{}
	given    []string
	heads    []http.Header
	hosts    []string
	refuse   string // an input that holds this is refused
	addr     string // its own address: the Host it is given
	seen     []http.Header
	seenHost []string
	seenFrom []string // the connection each came on
	seenURI  []string
	proves   string // the host token it answers proof requests with, as live.py does; "": it answers them 401
	squat    bool   // it answers proof requests as a process that took its address would: for live.py's own address
	replay   bool   // it keeps its first proof and answers every later proof request with it, as a process that recorded one would
	kept     string // that first proof
	unmarked bool   // its stream's reply does not say that the token was good
	seenMu   sync.Mutex
	most     int // streams open at once, as live.py allows a token (STREAMS_PER_GRANT); 0: any number
	streams  int // under counted, not mu: a test holds mu to stall inputs
	counted  sync.Mutex
	mu       sync.Mutex
}

// ServeHTTP answers as live.py does: its files to anyone, with no token looked at; /v1 only with the token, and a reply to a
// request whose token was good says so (authedField).
func (c *canvas) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	c.seenMu.Lock()
	c.seen, c.seenHost = append(c.seen, r.Header.Clone()), append(c.seenHost, r.Host)
	c.seenFrom, c.seenURI = append(c.seenFrom, r.RemoteAddr), append(c.seenURI, r.URL.RequestURI())
	unmarked, proves, squat, replay := c.unmarked, c.proves, c.squat, c.replay
	c.seenMu.Unlock()
	if r.URL.Path == "/v1/proof" && proves != "" {
		host := strings.ToLower(r.Host)
		if squat { // it can only pass the request on to live.py, which answers its own name
			host = "127.0.0.1:7447"
		}
		proof := hmacHex(proves, "frostline-view proof "+host+" "+r.URL.Query().Get("n"))
		if replay {
			c.seenMu.Lock()
			if c.kept == "" {
				c.kept = proof
			} else {
				proof = c.kept
			}
			c.seenMu.Unlock()
		}
		_, _ = fmt.Fprintf(w, `{"proof":%q}`, proof)
		return
	}
	if !strings.HasPrefix(r.URL.Path, "/v1/") {
		_, _ = io.WriteString(w, "a file of the page")
		return
	}
	if r.Header.Get("Authorization") != "Bearer "+token {
		w.WriteHeader(http.StatusUnauthorized)
		return
	}
	if !unmarked || !strings.HasPrefix(r.URL.Path, "/v1/stream") {
		w.Header().Set(authedField, "1")
	}
	if r.Method == http.MethodPost {
		body, _ := io.ReadAll(r.Body)
		c.mu.Lock()
		defer c.mu.Unlock()
		c.given, c.heads, c.hosts = append(c.given, string(body)), append(c.heads, r.Header), append(c.hosts, r.Host)
		if c.refuse != "" && strings.Contains(string(body), c.refuse) {
			w.WriteHeader(http.StatusConflict)
			return
		}
		w.WriteHeader(http.StatusAccepted)
		return
	}
	if !strings.HasPrefix(r.URL.Path, "/v1/stream") {
		_, _ = io.WriteString(w, "{}")
		return
	}
	c.counted.Lock()
	if c.most > 0 && c.streams >= c.most {
		c.counted.Unlock()
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusTooManyRequests)
		_, _ = io.WriteString(w, `{"error":"streams","message":"Too many streams open with this link."}`)
		return
	}
	c.streams++
	c.counted.Unlock()
	defer func() { c.counted.Lock(); c.streams--; c.counted.Unlock() }()
	w.Header().Set("Content-Type", streamType)
	flush, _ := w.(http.Flusher)
	flush.Flush()
	for n := 1; ; n++ {
		select {
		case p := <-c.pictures:
			_, _ = fmt.Fprintf(w, "{\"device\":\"phone\",\"source\":\"frames\",\"frame\":%d,\"type\":\"image/jpeg\",\"bytes\":%d}\n%s", n, len(p), p)
			flush.Flush()
		case f := <-c.framed:
			media := ""
			if f.media != "" {
				media = `,"media":` + f.media
			}
			_, _ = fmt.Fprintf(w, "{\"device\":\"phone\",\"source\":\"frames\",\"frame\":%d,\"type\":\"image/jpeg\",\"bytes\":%d%s}\n%s", n, len(f.body), media, f.body)
			flush.Flush()
		case line := <-c.lines:
			_, _ = io.WriteString(w, line+"\n")
			flush.Flush()
		case <-c.revoke:
			panic(http.ErrAbortHandler) // as live.py ends a revoked grant's connections
		case <-r.Context().Done():
			return
		}
	}
}

func start(t *testing.T) (*canvas, *server, string) {
	t.Helper()
	return startWith(t, func(*canvas, *server) {})
}

// startWith is start, with the stand-in and the edge set up by with before either serves.
func startWith(t *testing.T, with func(*canvas, *server)) (*canvas, *server, string) {
	t.Helper()
	c := &canvas{t: t, pictures: make(chan []byte, 64), framed: make(chan framedPicture, 64), lines: make(chan string), revoke: make(chan struct{})}
	up, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	c.addr = up.Addr().String()
	behind := &http.Server{Handler: c, ReadHeaderTimeout: time.Second, IdleTimeout: 80 * time.Millisecond, ErrorLog: nil}
	go func() { _ = behind.Serve(up) }()
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	s := &server{lanes: 2, conns: map[net.Conn]*held{}, hosts: allowedHosts(l.Addr().String(), nil), upstreamHost: c.addr,
		upstream: func(ctx context.Context) (net.Conn, error) {
			var d net.Dialer
			return d.DialContext(ctx, "tcp", up.Addr().String())
		}}
	with(c, s)
	ctx, stop := context.WithCancel(t.Context())
	go s.serve(ctx, l)
	t.Cleanup(func() { stop(); _ = l.Close(); _ = behind.Close() })
	return c, s, l.Addr().String()
}

// page is a stand-in page: its stream, the connections it opened, and the screen it put together.
type page struct {
	t        *testing.T
	at       string
	stream   *http.Response
	in       *bufio.Reader
	hello    edgeHello
	words    chan map[string]any
	media    chan map[string]any // what the edge said of when frames were rendered (media.go)
	screen   *image.RGBA
	sessions []string // that a screen of the device was of, in turn
	seq      []uint32
	level    []byte
	sharper  [][]byte // for a frame it does not show yet
	drawn    map[uint32]bool
	frames   map[uint32]map[uint16][]byte
	shown    uint32
	index    byte
	loses    int // one packet in this many never comes
	kept     map[uint32]*image.RGBA
	moved    int
	checks   func(*image.RGBA) // of every frame it shows
	sockets  []*socket
	cols     int
	mu       sync.Mutex
}

type edgeHello struct {
	Viewer string `json:"viewer"`
	Levels []struct {
		Head []byte `json:"head"`
		Span int    `json:"span"`
	} `json:"levels"`
	Cell  int `json:"cell"`
	Lanes int `json:"lanes"`
}

func open(t *testing.T, at string) *page {
	t.Helper()
	p, status := try(t, at)
	if p == nil {
		t.Fatalf("the stream: %d", status)
	}
	return p
}

// try asks for a page's stream as open does; a page only when the canvas server let it in.
func try(t *testing.T, at string) (*page, int) {
	t.Helper()
	request, err := http.NewRequestWithContext(t.Context(), http.MethodGet, "http://"+at+"/v1/stream?d=phone:frames&tiles=1", http.NoBody)
	if err != nil {
		t.Fatal(err)
	}
	request.Header.Set("Authorization", "Bearer "+token)
	reply, err := (&http.Client{Transport: &http.Transport{}}).Do(request)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = reply.Body.Close() })
	if reply.StatusCode != http.StatusOK {
		return nil, reply.StatusCode
	}
	p := &page{t: t, at: at, stream: reply, in: bufio.NewReader(reply.Body), words: make(chan map[string]any, 256), media: make(chan map[string]any, 256), drawn: map[uint32]bool{}, frames: map[uint32]map[uint16][]byte{}}
	line, err := p.in.ReadBytes('\n')
	if err != nil || json.Unmarshal(line, &p.hello) != nil || p.hello.Viewer == "" {
		t.Fatalf("no hello of the edge: %s %v", line, err)
	}
	return p, reply.StatusCode
}

// dial opens one connection beside the stream, as a browser does; nil when the edge ends it.
func (p *page) dial(viewer, tok string, talk bool) *socket {
	p.t.Helper()
	c, err := net.Dial("tcp", p.at)
	if err != nil {
		p.t.Fatal(err)
	}
	p.t.Cleanup(func() { _ = c.Close() })
	_, _ = fmt.Fprintf(c, "GET /v1/pictures HTTP/1.1\r\nHost: %[1]s\r\nOrigin: http://%[1]s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: %[2]s\r\n\r\n",
		p.at, base64.StdEncoding.EncodeToString([]byte("0123456789abcdef")))
	from := bufio.NewReader(c)
	reply, err := readHead(from)
	if err != nil || !strings.Contains(reply.first, " 101 ") {
		p.t.Fatalf("no WebSocket: %v %v", reply, err)
	}
	k := &socket{conn: c, from: from}
	hello, _ := json.Marshal(map[string]any{"viewer": viewer, "token": tok, "talk": talk})
	p.say(k, hello)
	return k
}

// say sends one message masked, as a browser must.
func (p *page) say(k *socket, body []byte) {
	frame := []byte{0x80 | opBinary, 0x80 | 126, byte(len(body) >> 8), byte(len(body)), 1, 2, 3, 4}
	for i, b := range body {
		frame = append(frame, b^byte(i&3+1))
	}
	_, _ = k.conn.Write(frame)
}

// hear reads one message of the edge's.
func hear(k *socket) ([]byte, error) {
	var h [10]byte
	if _, err := io.ReadFull(k.from, h[:2]); err != nil {
		return nil, err
	}
	op, size := h[0]&15, int(h[1])
	if size == 126 {
		if _, err := io.ReadFull(k.from, h[:2]); err != nil {
			return nil, err
		}
		size = int(binary.BigEndian.Uint16(h[:]))
	}
	body := make([]byte, size)
	if _, err := io.ReadFull(k.from, body); err != nil || size > 0 {
		return body, err
	}
	if op == opPing { // a browser answers it by itself; the edge ends a connection that says nothing for idleLimit
		if _, err := k.conn.Write([]byte{0x80 | opPong, 0x80, 1, 2, 3, 4}); err != nil {
			return nil, err
		}
	}
	return hear(k)
}

func (p *page) run(answer bool) {
	talk := p.dial(p.hello.Viewer, token, true)
	p.sockets = []*socket{talk}
	for range p.hello.Lanes {
		p.sockets = append(p.sockets, p.dial(p.hello.Viewer, token, false))
	}
	go func() {
		for {
			line, err := p.in.ReadBytes('\n')
			if err != nil {
				return
			}
			var g struct {
				Source  string `json:"source"`
				Session string `json:"session"`
				W, H    int
				Bytes   int  `json:"bytes"`
				Index   byte `json:"index"`
			}
			_ = json.Unmarshal(line, &g)
			if g.Source == "grid" {
				p.mu.Lock()
				p.index, p.shown, p.frames = g.Index, 0, map[uint32]map[uint16][]byte{}
				p.sessions = append(p.sessions, g.Session)
				p.cols = (g.W + cellSize - 1) / cellSize
				rows := (g.H + cellSize - 1) / cellSize
				p.screen, p.seq = image.NewRGBA(image.Rect(0, 0, p.cols*cellSize, rows*cellSize)), make([]uint32, p.cols*rows)
				p.level, p.sharper = make([]byte, p.cols*rows), nil
				p.mu.Unlock()
			}
			body := make([]byte, g.Bytes)
			if _, err := io.ReadFull(p.in, body); err != nil {
				return
			}
			switch g.Source {
			case "tiles":
				p.draw(body)
			case "media":
				p.heardMedia(line)
			}
		}
	}()
	for _, k := range p.sockets {
		go func() {
			for {
				body, err := hear(k)
				if err != nil {
					return
				}
				switch {
				case body[0] == kindMedia:
					p.heardMedia(body[1:])
				case body[0] == kindWords:
					var w map[string]any
					_ = json.Unmarshal(body[1:], &w)
					select {
					case p.words <- w:
					default:
					}
				case (p.loses == 0 || rand.IntN(p.loses) != 0) && p.draw(body) && answer:
					p.receipt(talk)
				}
			}
		}()
	}
}

func (p *page) heardMedia(line []byte) {
	var m map[string]any
	if json.Unmarshal(line, &m) != nil {
		p.t.Errorf("a media record that is none: %q", line)
		return
	}
	p.media <- m
}

// framedPicture is a picture and the `media` its frames record says, as JSON; "" says none.
type framedPicture struct {
	media string
	body  []byte
}

func (p *page) receipt(k *socket) {
	p.mu.Lock()
	defer p.mu.Unlock()
	newest := uint32(0)
	for n := range p.drawn {
		newest = max(newest, n)
	}
	out := make([]byte, 1+receiptHead+shownSize)
	out[0] = kindTiles
	binary.BigEndian.PutUint32(out[1:], newest)
	for i := range uint32(window) {
		if p.drawn[newest-i] {
			out[11+i/8] |= 1 << (i % 8)
		}
	}
	out[1+receiptHead] = p.index
	binary.BigEndian.PutUint32(out[2+receiptHead:], p.shown)
	p.say(k, out)
}

// draw takes a packet as review/canvas/src/lib/tiles.ts does: a frame is shown when all of it is there.
func (p *page) draw(b []byte) bool {
	p.mu.Lock()
	defer p.mu.Unlock()
	if len(b) > packetHead {
		if p.screen == nil {
			return false
		}
		s := b[packetHead:]
		if s[0] != p.index { // of a screen before this one
			return false
		}
		seq, base := binary.BigEndian.Uint32(s[1:]), binary.BigEndian.Uint32(s[5:])
		part, parts := binary.BigEndian.Uint16(s[11:]), binary.BigEndian.Uint16(s[13:])
		switch {
		case parts == 0:
			if base > p.shown {
				p.sharper = append(p.sharper, s)
			} else {
				p.put(s, true)
			}
		case seq > p.shown:
			if p.frames[seq] == nil {
				p.frames[seq] = map[uint16][]byte{}
			}
			p.frames[seq][part] = s
			if len(p.frames[seq]) == int(parts) && base <= p.shown {
				if p.kept == nil {
					p.kept = map[uint32]*image.RGBA{}
				}
				p.kept[p.shown] = &image.RGBA{Pix: bytes.Clone(p.screen.Pix), Stride: p.screen.Stride, Rect: p.screen.Rect}
				for _, one := range p.frames[seq] {
					if one[9] == movedLevel {
						p.shift(one, p.kept[base])
					}
				}
				for _, one := range p.frames[seq] {
					if one[9] != movedLevel {
						p.put(one, false)
					}
				}
				p.shown = seq
				later := p.sharper
				p.sharper = nil
				for _, one := range later {
					if binary.BigEndian.Uint32(one[5:]) > seq {
						p.sharper = append(p.sharper, one)
					} else {
						p.put(one, true)
					}
				}
				if p.checks != nil {
					p.checks(p.screen)
				}
			}
		}
	}
	p.drawn[binary.BigEndian.Uint32(b[1:])] = true
	return true
}

func (p *page) shift(s []byte, from *image.RGBA) {
	seq, set := binary.BigEndian.Uint32(s[1:]), (len(p.seq)+7)/8
	if from == nil {
		p.t.Error("moved from a frame the page never showed")
		return
	}
	for k := range int(s[10]) {
		at := stripHead + k*(2+set)
		by := int(int16(binary.BigEndian.Uint16(s[at:])))
		for i := range p.seq {
			if s[at+2+i/8]>>(i%8)&1 == 0 {
				continue
			}
			p.seq[i], p.level[i] = seq, movedLevel
			p.moved++
			to := image.Rect(i%p.cols*cellSize, i/p.cols*cellSize, (i%p.cols+1)*cellSize, (i/p.cols+1)*cellSize)
			draw.Draw(p.screen, to, from, to.Min.Add(image.Pt(0, by)), draw.Src)
		}
	}
}

// put draws tiles; sharper ones only where the screen still shows what they are of, and coarser.
func (p *page) put(s []byte, sharper bool) {
	seq, level, count := binary.BigEndian.Uint32(s[1:]), int(s[9]), int(s[10])
	span, head := p.hello.Levels[level].Span, bytes.Clone(p.hello.Levels[level].Head)
	for at := 2; ; at += 2 + int(binary.BigEndian.Uint16(head[at+2:])) {
		if head[at+1] == 0xc0 {
			binary.BigEndian.PutUint16(head[at+5:], uint16(count*cellSize))
			break
		}
	}
	m, err := jpeg.Decode(io.MultiReader(bytes.NewReader(head), bytes.NewReader(s[stripHead+count*tileHead:]), bytes.NewReader([]byte{0xff, 0xd9})))
	if err != nil {
		p.t.Errorf("a strip that is no picture: %v", err)
		return
	}
	for i := range count {
		at := stripHead + i*tileHead
		x, y, mask := int(s[at]), int(s[at+1]), binary.BigEndian.Uint16(s[at+2:])
		for bit := range span * span {
			if mask>>bit&1 == 0 {
				continue
			}
			cell := (y+bit/span)*p.cols + x + bit%span
			if sharper && (p.seq[cell] > seq || s[9] >= p.level[cell]) {
				continue
			}
			p.seq[cell], p.level[cell] = seq, s[9]
			for py := range cellSize {
				for px := range cellSize {
					p.screen.Set((x+bit%span)*cellSize+px, (y+bit/span)*cellSize+py, m.At((bit%span*cellSize+px)/span, i*cellSize+(bit/span*cellSize+py)/span))
				}
			}
		}
	}
}

func picture(c color.RGBA, patch image.Rectangle) []byte {
	m := image.NewRGBA(image.Rect(0, 0, 402, 874))
	for y := range 874 {
		for x := range 402 {
			m.Set(x, y, color.RGBA{200, 200, 200, 255})
			if image.Pt(x, y).In(patch) {
				m.Set(x, y, c)
			}
		}
	}
	var out bytes.Buffer
	_ = jpeg.Encode(&out, m, &jpeg.Options{Quality: 90})
	return out.Bytes()
}

func eventually(t *testing.T, what string, is func() bool) {
	t.Helper()
	within(t, 5*time.Second, what, is)
}

func within(t *testing.T, most time.Duration, what string, is func() bool) {
	t.Helper()
	for end := time.Now().Add(most); time.Now().Before(end); time.Sleep(5 * time.Millisecond) {
		if is() {
			return
		}
	}
	t.Fatalf("not in time: %s", what)
}

func (p *page) shows(x, y int, want color.RGBA) func() bool {
	return func() bool {
		p.mu.Lock()
		defer p.mu.Unlock()
		if p.screen == nil {
			return false
		}
		got := p.screen.RGBAAt(x, y)
		near := func(a, b uint8) bool { return max(a, b)-min(a, b) < 24 }
		return near(got.R, want.R) && near(got.G, want.G) && near(got.B, want.B)
	}
}

func TestAPagePutsTheScreenTogetherFromTiles(t *testing.T) {
	c, _, at := start(t)
	p := open(t, at)
	p.run(true)
	red, blue := color.RGBA{200, 30, 30, 255}, color.RGBA{30, 30, 200, 255}
	c.pictures <- picture(red, image.Rect(0, 0, 200, 874))
	eventually(t, "the first picture", func() bool { return p.shows(100, 800, red)() && p.shows(390, 870, color.RGBA{200, 200, 200, 255})() })
	p.mu.Lock()
	before := len(p.drawn)
	p.mu.Unlock()
	c.pictures <- picture(blue, image.Rect(0, 0, 40, 40)) // the rest of the left side goes grey
	eventually(t, "the second picture", func() bool { return p.shows(10, 10, blue)() && p.shows(100, 800, color.RGBA{200, 200, 200, 255})() })
	if before == 0 {
		t.Fatal("no packet was counted")
	}
}

// article is a long page of something like text, three times as fine as the screen; the device shows a part of it between two bars.
func article(high int) *image.RGBA {
	random := rand.New(rand.NewPCG(1, 2))
	m := image.NewRGBA(image.Rect(0, 0, 402, high*3))
	draw.Draw(m, m.Rect, image.White, image.Point{}, draw.Src)
	for line := 0; line+72 < high*3; line += 72 {
		for x := 10; x < 380; {
			w := 2 + random.IntN(6)
			if random.IntN(5) > 0 {
				y, h := line+random.IntN(20), 10+random.IntN(30)
				draw.Draw(m, image.Rect(x, y, x+w, y+h), image.Black, image.Point{}, draw.Src)
			}
			x += w + 1 + random.IntN(4)
		}
	}
	return m
}

// part is the screen with the article scrolled by thirds of a point, under a bar at the top and the bottom.
func part(article *image.RGBA, thirds int) []byte {
	m := image.NewRGBA(image.Rect(0, 0, 402, 874))
	for y := range 874 {
		for x := range 402 {
			sum := 0
			for k := range 3 {
				sum += int(article.Pix[article.PixOffset(x, y*3+thirds+k)])
			}
			v := uint8(sum / 3)
			m.SetRGBA(x, y, color.RGBA{v, v, v, 255})
		}
	}
	draw.Draw(m, image.Rect(0, 0, 402, 70), image.NewUniform(color.RGBA{40, 90, 200, 255}), image.Point{}, draw.Src)
	draw.Draw(m, image.Rect(0, 800, 402, 874), image.NewUniform(color.RGBA{220, 220, 220, 255}), image.Point{}, draw.Src)
	var out bytes.Buffer
	_ = jpeg.Encode(&out, m, &jpeg.Options{Quality: 70})
	return out.Bytes()
}

// What scrolls is moved on the page, not sent again: half a pixel off at most however far it went, whatever is lost on the way,
// and as the device has it once it rests.
func TestWhatScrollsIsMoved(t *testing.T) {
	long := article(3000)
	for _, loses := range []int{0, 5} {
		t.Run(fmt.Sprint("one in ", loses), func(t *testing.T) {
			c, _, at := start(t)
			p := open(t, at)
			p.loses = loses
			p.run(true)
			shown := func() uint32 {
				p.mu.Lock()
				defer p.mu.Unlock()
				return p.shown
			}
			c.pictures <- part(long, 0)
			within(t, 30*time.Second, "the first picture", func() bool { return shown() > 0 })
			time.Sleep(700 * time.Millisecond)
			thirds := 0
			for _, by := range []int{7, 40, 90, 160, 200, 170, 120, 100, 81, 62, 47, 31, 22, 13, 8, 5, 2, 1, -50, -80, -31} {
				thirds += by
				was := shown()
				c.pictures <- part(long, thirds)
				// Only the frames the page shows move cells, and with a packet in five gone a frame comes whole only after
				// what was lost of it went again: a picture every 60 ms, whatever the page shows, replaced frames before they
				// came, and on a busy box the page showed none of them until the scroll stopped. The next picture comes once
				// the page shows this one. A part goes again after up to 2 s (patience), and a part can be lost twice: 30 s is
				// a hang bound, not a pace.
				within(t, 30*time.Second, "the page shows the picture", func() bool { return shown() > was })
				time.Sleep(60 * time.Millisecond)
			}
			want, _ := jpeg.Decode(bytes.NewReader(part(long, thirds)))
			off := func(most int) func() bool {
				return func() bool {
					p.mu.Lock()
					defer p.mu.Unlock()
					sum, n := 0, 0
					for y := 80; y < 790; y += 3 {
						for x := 20; x < 380; x += 3 {
							a, _, _, _ := want.At(x, y).RGBA()
							d := int(a>>8) - int(p.screen.RGBAAt(x, y).R)
							sum += max(d, -d)
							n++
						}
					}
					return sum <= most*n
				}
			}
			eventually(t, "the place it scrolled to", off(26)) // half a pixel off
			eventually(t, "as the device has it", off(6))
			p.mu.Lock()
			defer p.mu.Unlock()
			if p.moved < 500-60*loses { // fewer frames come whole where packets are lost
				t.Errorf("only %d cells were moved", p.moved)
			}
		})
	}
}

// Every picture is of one colour all over. With one packet in five gone, whatever frame the page shows is one of them, whole.
func TestAPageNeverShowsAMixOfTwoScreens(t *testing.T) {
	c, _, at := start(t)
	p := open(t, at)
	p.loses = 5
	shown := 0
	p.checks = func(m *image.RGBA) {
		shown++
		first := m.RGBAAt(0, 0)
		for y := 0; y < 874; y += 9 {
			for x := 0; x < 402; x += 9 {
				if got := m.RGBAAt(x, y); max(got.R, first.R)-min(got.R, first.R) > 12 {
					t.Errorf("frame %d shows %v at 0,0 and %v at %d,%d", p.shown, first, got, x, y)
					return
				}
			}
		}
	}
	p.run(true)
	for i := range 60 {
		c.pictures <- picture(color.RGBA{uint8(40 + i%5*50), 90, 90, 255}, image.Rect(0, 0, 402, 874))
		time.Sleep(16 * time.Millisecond)
	}
	last := color.RGBA{20, 220, 20, 255}
	c.pictures <- picture(last, image.Rect(0, 0, 402, 874))
	eventually(t, "the last picture", p.shows(200, 400, last))
	p.mu.Lock()
	defer p.mu.Unlock()
	if shown < 3 {
		t.Errorf("only %d frames were shown", shown)
	}
}

// A page that lies about what it has changes its own pictures and nobody else's.
func TestAForgedReceiptHurtsItsOwnPageOnly(t *testing.T) {
	c, _, at := start(t)
	liar, honest := open(t, at), open(t, at)
	liar.run(false)
	honest.run(true)
	for i := range 40 {
		forged := make([]byte, 1+receiptHead+shownSize*(i%4))
		for n := range forged {
			forged[n] = byte(rand.IntN(256))
		}
		forged[0] = kindTiles
		liar.say(liar.sockets[0], forged[:len(forged)-i%3])
		binary.BigEndian.PutUint32(forged[1:], 1) // one that passes, with frames that never went
		liar.say(liar.sockets[1], forged)
		c.pictures <- picture(color.RGBA{uint8(i * 5), 30, 30, 255}, image.Rect(0, 0, 402, 874)) // either page's stream gets it
		c.pictures <- picture(color.RGBA{uint8(i * 5), 30, 30, 255}, image.Rect(0, 0, 402, 874))
	}
	last := color.RGBA{20, 220, 20, 255}
	for range 8 {
		c.pictures <- picture(last, image.Rect(0, 0, 402, 874))
	}
	eventually(t, "the honest page's picture", honest.shows(200, 400, last))
}

func TestOnlyWhatChangedGoes(t *testing.T) {
	c, s, at := start(t)
	p := open(t, at)
	p.run(true)
	red, blue := color.RGBA{200, 30, 30, 255}, color.RGBA{30, 30, 200, 255}
	c.pictures <- picture(red, image.Rect(0, 0, 32, 32))
	eventually(t, "the first picture", p.shows(16, 16, red))
	time.Sleep(restAfter + 300*time.Millisecond) // it is sharp
	p.mu.Lock()
	was := append([]uint32(nil), p.seq...)
	p.mu.Unlock()
	c.pictures <- picture(blue, image.Rect(0, 0, 32, 32))
	eventually(t, "the changed cell", p.shows(16, 16, blue))
	time.Sleep(restAfter + 200*time.Millisecond)
	p.mu.Lock()
	defer p.mu.Unlock()
	changed := 0
	for i := range was {
		if p.seq[i] != was[i] {
			changed++
		}
	}
	if changed != 1 {
		t.Errorf("%d cells went again for one that changed", changed)
	}
	_ = s
}

// A device name that is used again is another device: nothing of the one before goes to the page once the canvas server said so.
func TestAPictureGoesWithItsDeviceSession(t *testing.T) {
	c, _, at := start(t)
	p := open(t, at)
	p.run(true)
	red, blue, grey := color.RGBA{200, 30, 30, 255}, color.RGBA{30, 30, 200, 255}, color.RGBA{200, 200, 200, 255}
	c.lines <- `{"device":"phone","source":"status","live":1,"session":"s1"}`
	c.pictures <- picture(red, image.Rect(0, 0, 100, 874))
	eventually(t, "the first picture", p.shows(16, 16, red))
	p.mu.Lock()
	p.checks = func(m *image.RGBA) {
		if got := m.RGBAAt(16, 16); got.R > 150 && got.B < 100 {
			t.Error("the ended session's screen, after the next one began")
		}
	}
	p.mu.Unlock()
	c.lines <- `{"device":"phone","source":"status","live":0,"why":"ended"}`
	c.lines <- `{"device":"phone","source":"status","live":1,"session":"s2"}`
	c.pictures <- picture(blue, image.Rect(200, 0, 402, 874)) // its left side was never red
	eventually(t, "the next session's picture", func() bool { return p.shows(300, 16, blue)() && p.shows(16, 16, grey)() })
	p.mu.Lock()
	defer p.mu.Unlock()
	if !slices.Equal(p.sessions, []string{"s1", "s2"}) {
		t.Errorf("the page was told of screens of %q", p.sessions)
	}
}

func TestWhatWaitsOfAnEndedSessionIsDropped(t *testing.T) {
	one, v := 1, &viewer{wake: make(chan struct{}, 1), devices: map[string]*screen{}, sessions: map[string]string{}}
	old := &record{Device: "phone", Source: "frames", body: picture(color.RGBA{}, image.Rectangle{}), at: time.Now()}
	v.put(old)
	v.put(&record{Device: "phone", Source: "status", Session: "s2", Live: &one})
	if s := v.devices["phone"]; s == nil || s.next != nil {
		t.Error("a picture of the ended session still waits")
	}
}

// noise is a picture no packet holds much of.
func noise() []byte {
	m := image.NewRGBA(image.Rect(0, 0, 402, 874))
	for i := range m.Pix {
		m.Pix[i] = byte(rand.IntN(256))
	}
	var out bytes.Buffer
	_ = jpeg.Encode(&out, m, &jpeg.Options{Quality: 90})
	return out.Bytes()
}

// One device whose whole screen changes all the time, and one with a small change now and then.
func TestABusyDeviceLeavesTheOthersTheirShare(t *testing.T) {
	now := time.Now()
	busy, calm := &grid{}, &grid{}
	w := &sender{seen: newReceipts(now), devices: []*device{{grid: busy, sources: []source{busy}}, {grid: calm, sources: []source{calm}}}}
	show := func(g *grid, body []byte) {
		if _, err := g.show(body, now); err != nil {
			t.Fatal(err)
		}
	}
	waited, most, turns := 0, 0, 0
	for i := range 300 {
		if i%10 == 0 { // busy always has a new frame
			show(busy, noise())
		}
		if i%30 == 0 {
			show(calm, picture(color.RGBA{uint8(i), 0, 0, 255}, image.Rect(0, 0, 32, 32)))
		}
		p := w.gather(room{now, packetLimit, 20000, 1 << 10}, false)
		if p == nil {
			continue
		}
		if p.from == calm {
			turns++
		}
		if waited++; len(calm.queue) == 0 && calm.sent == calm.seq {
			waited = 0
		}
		most = max(most, waited)
	}
	if turns < 10 || most > 60 {
		t.Errorf("the calm device had %d turns, and once waited %d strips", turns, most)
	}
	if w.devices[0].spent <= w.devices[1].spent {
		t.Errorf("the busy device got %d bytes, the calm one %d", w.devices[0].spent, w.devices[1].spent)
	}
}

// W5: a page that takes nothing holds up the canvas server's stream, not the edge's memory.
func TestRecordsAPageDoesNotTakeStopTheReading(t *testing.T) {
	ctx, stop := context.WithCancel(t.Context())
	defer stop()
	v := &viewer{wake: make(chan struct{}, 1), devices: map[string]*screen{}, sessions: map[string]string{}}
	from, to := io.Pipe()
	go func() { _ = v.read(ctx, from) }()
	chunk := fmt.Sprintf("{\"device\":\"phone\",\"source\":\"calls\",\"bytes\":%d}\n%s", 1<<20, make([]byte, 1<<20))
	wrote := make(chan int, 64)
	go func() {
		for i := range 64 {
			if _, err := fmt.Fprintf(to, "%x\r\n%s\r\n", len(chunk), chunk); err != nil {
				return
			}
			wrote <- i
		}
	}()
	eventually(t, "the first records", func() bool { return len(wrote) >= 3 })
	time.Sleep(300 * time.Millisecond)
	if n := len(wrote); n > 6 {
		t.Errorf("%d MiB were read for a page that takes none", n)
	}
	for taken := 0; taken < 64; { // and goes on as the page takes them, none lost
		v.mu.Lock()
		talk, _ := v.said(1 << 20)
		v.mu.Unlock()
		if taken += len(talk); len(talk) == 0 {
			time.Sleep(time.Millisecond)
		}
	}
	v.mu.Lock()
	defer v.mu.Unlock()
	if v.talking != 0 {
		t.Errorf("%d bytes counted in an empty queue", v.talking)
	}
}

// stub is a source that always has something of one urgency.
type stub struct {
	how   urgency
	taken int
}

func (s *stub) due(time.Time) (urgency, time.Duration) { return s.how, 0 }
func (s *stub) lost(*parcel)                           {}
func (s *stub) take(r room) *parcel {
	s.taken++
	return &parcel{body: make([]byte, r.limit)}
}

// Urgency is between the sources of one device. It buys a device nothing over another.
func TestUrgencyIsWithinADevice(t *testing.T) {
	first, second, other := &stub{how: beside}, &stub{how: spare}, &stub{how: beside}
	w := &sender{seen: newReceipts(time.Now()), devices: []*device{{grid: &grid{}, sources: []source{second, first}}, {grid: &grid{}, sources: []source{other}}}}
	for range 20 {
		w.gather(room{time.Now(), 100, 1000, 1 << 10}, true)
	}
	if first.taken != 10 || other.taken != 10 || second.taken != 0 {
		t.Errorf("turns: %d, %d and %d", first.taken, other.taken, second.taken)
	}
}

// A page that asks for no tiles has its stream as the canvas server sends it.
func TestAStreamWithoutTilesGoesThrough(t *testing.T) {
	c, _, at := start(t)
	request, err := http.NewRequestWithContext(t.Context(), http.MethodGet, "http://"+at+"/v1/stream?d=phone:frames", http.NoBody)
	if err != nil {
		t.Fatal(err)
	}
	request.Header.Set("Authorization", "Bearer "+token)
	reply, err := (&http.Client{Transport: &http.Transport{}}).Do(request)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = reply.Body.Close() }()
	c.pictures <- []byte("a picture")
	in := bufio.NewReader(reply.Body)
	line, err := in.ReadString('\n')
	body := make([]byte, 9)
	if _, e := io.ReadFull(in, body); err != nil || e != nil || !strings.Contains(line, `"frames"`) || string(body) != "a picture" {
		t.Errorf("%q %q %v %v", line, body, err, e)
	}
}

func TestAPictureOfABoundlessSizeIsNotRead(t *testing.T) {
	body := picture(color.RGBA{}, image.Rectangle{})
	for at := 2; ; at += 2 + int(binary.BigEndian.Uint16(body[at+2:])) {
		if body[at+1] == 0xc0 {
			binary.BigEndian.PutUint32(body[at+5:], 8000<<16|8000)
			break
		}
	}
	if _, err := (&grid{}).show(body, time.Now()); err == nil {
		t.Error("256 MB for one picture")
	}
}

// A revoke ends the stream at the canvas server. The page gets nothing more, also not what the edge holds for it, and its id opens nothing.
func TestARevokeEndsEveryConnectionOfThePage(t *testing.T) {
	c, s, at := start(t)
	p := open(t, at)
	p.run(false) // a page that answers nothing: pictures wait in the edge
	for i := range 20 {
		c.pictures <- picture(color.RGBA{uint8(i * 10), 30, 30, 255}, image.Rect(0, 0, 402, 874))
	}
	eventually(t, "a picture", func() bool { p.mu.Lock(); defer p.mu.Unlock(); return len(p.drawn) > 0 })
	close(c.revoke)
	eventually(t, "the page's id to go", func() bool { _, ok := s.viewers.Load(p.hello.Viewer); return !ok })
	eventually(t, "the edge to hold no connection of it", func() bool { s.mu.Lock(); defer s.mu.Unlock(); return len(s.conns) == 0 })
	k := p.dial(p.hello.Viewer, token, false)
	if _, err := hear(k); err == nil {
		t.Error("the id of an ended page opened a connection")
	}
}

func TestAConnectionNeedsThePagesIdAndItsToken(t *testing.T) {
	c, s, at := start(t)
	p := open(t, at)
	c.pictures <- picture(color.RGBA{200, 30, 30, 255}, image.Rect(0, 0, 402, 874))
	for _, bad := range [][2]string{{p.hello.Viewer, "another"}, {p.hello.Viewer, ""}, {"0123", token}, {"", ""}} {
		if _, err := hear(p.dial(bad[0], bad[1], true)); err == nil {
			t.Errorf("%q with %q was let in", bad[0], bad[1])
		}
	}
	found, _ := s.viewers.Load(p.hello.Viewer)
	link, _ := found.(*tileLink)
	if link.talk != nil || len(link.sockets) != 0 {
		t.Error("a refused connection is one of the page's")
	}
}

func TestAWebSocketIsForThisHostsOwnPages(t *testing.T) {
	_, s, at := start(t)
	s.origin = "http://review.test"
	for origin, want := range map[string]string{"": "403", "http://evil.test": "403", "null": "403", "http://" + at + ".evil.test": "403", "http://" + at: "101", "https://" + at: "101",
		"http://review.test": "101"} {
		c, err := net.Dial("tcp", at)
		if err != nil {
			t.Fatal(err)
		}
		_, _ = fmt.Fprintf(c, "GET /v1/pictures HTTP/1.1\r\nHost: %s\r\nOrigin: %s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: YWJj\r\n\r\n", at, origin)
		reply, err := readHead(bufio.NewReader(c))
		_ = c.Close()
		if err != nil || !strings.Contains(reply.first, " "+want+" ") {
			t.Errorf("origin %q: %v %v, want %s", origin, reply, err, want)
		}
	}
}

func TestATokenHoldsAFewConnectionsOnly(t *testing.T) {
	_, s, at := start(t)
	in := func() (n int) {
		s.viewers.Range(func(_, v any) bool {
			l, _ := v.(*tileLink)
			l.mu.Lock()
			defer l.mu.Unlock()
			n += len(l.sockets)
			return true
		})
		return n
	}
	p := open(t, at)
	for range maxSockets + 3 {
		p.dial(p.hello.Viewer, token, false)
	}
	eventually(t, "a page's fill", func() bool { return in() == maxSockets })
	for range maxOfToken/maxSockets + 1 {
		more := open(t, at)
		for range maxSockets {
			more.dial(more.hello.Viewer, token, false)
		}
	}
	eventually(t, "the token's fill", func() bool { return in() == maxOfToken })
	time.Sleep(50 * time.Millisecond)
	if n := in(); n != maxOfToken {
		t.Errorf("one token holds %d connections", n)
	}
}

// counted is how many connections the edge counts beside its pages' streams.
func counted(s *server) (n int) {
	s.viewers.Range(func(_, v any) bool {
		l, _ := v.(*tileLink)
		l.mu.Lock()
		defer l.mu.Unlock()
		n += len(l.sockets)
		return true
	})
	return n
}

// A page's connections break in every way, again and again: each gives its place back. One that kept it would lock the page's own
// token out once maxOfToken of them had broken.
func TestABrokenConnectionGivesItsPlaceBack(t *testing.T) {
	_, s, at := start(t)
	p := open(t, at)
	for round := range 8 {
		broken := make([]*socket, 0, maxSockets)
		for range maxSockets {
			broken = append(broken, p.dial(p.hello.Viewer, token, false))
		}
		eventually(t, "the fill", func() bool { return counted(s) == maxSockets })
		for i, k := range broken {
			switch (i + round) % 4 {
			case 0: // a reset
				if tcp, ok := k.conn.(*net.TCPConn); ok {
					_ = tcp.SetLinger(0)
				}
				_ = k.conn.Close()
			case 1: // an end
				_ = k.conn.Close()
			case 2: // half a frame, then the end
				_, _ = k.conn.Write([]byte{0x82, 0xfe, 9})
				_ = k.conn.Close()
			case 3: // a frame no page sends, and it stays open
				_, _ = k.conn.Write([]byte{0x02, 0x05, 1, 2, 3, 4, 5})
			}
		}
		eventually(t, "all places free", func() bool { return counted(s) == 0 })
	}
	eventually(t, "the stream alone is held", func() bool {
		s.mu.Lock()
		defer s.mu.Unlock()
		return len(s.conns) == 1
	})
}

// Many pages of one token ask at the same moment: the last place goes to one of them.
func TestPagesThatAskAtOnceNeverPassTheTokensLimit(t *testing.T) {
	for range 300 {
		s := &server{}
		pages := make([]*tileLink, maxOfToken)
		for i := range pages {
			pages[i] = &tileLink{server: s, ctx: t.Context(), id: strconv.Itoa(i), auth: "Bearer " + token, wake: make(chan struct{}, 1)}
			s.viewers.Store(pages[i].id, pages[i])
		}
		for _, p := range pages[1:] { // one place is left
			if !p.join(&socket{}, false) {
				t.Fatal("refused below the limit")
			}
		}
		var in atomic.Int64
		var asked sync.WaitGroup
		at := make(chan struct{})
		for _, p := range pages[:8] {
			asked.Go(func() {
				<-at
				if p.join(&socket{}, false) {
					in.Add(1)
				}
			})
		}
		close(at)
		asked.Wait()
		if n := in.Load(); n != 1 {
			t.Fatalf("%d connections took the last place", n)
		}
	}
}

// An input that waits in the edge when the page's token is taken back never reaches the canvas server.
func TestNoInputLandsAfterARevoke(t *testing.T) {
	c, s, at := start(t)
	p := open(t, at)
	p.run(true)
	c.mu.Lock() // the canvas server is busy with the first one
	for i := range int64(6) {
		p.input(p.sockets[0], i+1, 0, fmt.Sprint("key ", i+1))
	}
	time.Sleep(50 * time.Millisecond)
	close(c.revoke)
	eventually(t, "the page's end", func() bool { _, ok := s.viewers.Load(p.hello.Viewer); return !ok })
	c.mu.Unlock()
	p.input(p.sockets[0], 7, 0, "late")
	time.Sleep(200 * time.Millisecond)
	c.mu.Lock()
	defer c.mu.Unlock()
	if len(c.given) > 1 {
		t.Errorf("given after the revoke: %v", c.given)
	}
}

func (p *page) input(k *socket, id, run int64, what string) {
	body, _ := json.Marshal(input{ID: id, Run: run, Device: "phone", Body: json.RawMessage(`{"text":"` + what + `"}`)})
	p.say(k, append([]byte{kindWords}, body...))
}

func TestInputsGoOnceInOrderAndAreJudgedByTheCanvasServer(t *testing.T) {
	c, _, at := start(t)
	p := open(t, at)
	p.run(true)
	p.input(p.sockets[1], 2, 0, "two") // the second came first, and each comes on two connections
	p.input(p.sockets[2], 1, 0, "one")
	p.input(p.sockets[0], 1, 0, "one")
	p.input(p.sockets[0], 2, 0, "two")
	p.input(p.sockets[0], 3, 0, "three")
	got := map[float64]float64{}
	eventually(t, "the answers", func() bool {
		select {
		case w := <-p.words:
			list, _ := w["answers"].([]any)
			for _, a := range list {
				m, _ := a.(map[string]any)
				id, _ := m["id"].(float64)
				got[id], _ = m["status"].(float64)
			}
		default:
		}
		return len(got) == 3
	})
	c.mu.Lock()
	defer c.mu.Unlock()
	if want := []string{`{"text":"one"}`, `{"text":"two"}`, `{"text":"three"}`}; !slices.Equal(c.given, want) {
		t.Errorf("the canvas server was given %v", c.given)
	}
	for i := range c.heads {
		if c.heads[i].Get("Authorization") != "Bearer "+token || c.hosts[i] != c.addr {
			t.Errorf("an input without the page's own token, or not to the canvas server's own name: %v %v", c.heads[i], c.hosts[i])
		}
	}
}

func TestWhatWasMeantForAScreenThatNeverCameIsNotPlayed(t *testing.T) {
	c, _, at := start(t)
	c.refuse = "bad"
	p := open(t, at)
	p.run(true)
	p.input(p.sockets[0], 1, 0, "bad")
	p.input(p.sockets[0], 2, 0, "after it")
	p.input(p.sockets[0], 3, 1, "once the page knew")
	eventually(t, "the last input", func() bool { c.mu.Lock(); defer c.mu.Unlock(); return len(c.given) == 2 })
	if c.given[1] != `{"text":"once the page knew"}` {
		t.Errorf("played: %v", c.given)
	}
}

func TestAnIdleConnectionOutlivesTheCanvasServersPatience(t *testing.T) {
	_, _, at := start(t)
	conn, err := net.Dial("tcp", at)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = conn.Close() }()
	from := bufio.NewReader(conn)
	for range 3 {
		_, _ = fmt.Fprintf(conn, "POST /v1/d/phone/lease HTTP/1.1\r\nHost: %s\r\nAuthorization: Bearer %s\r\nContent-Length: 2\r\n\r\n{}", at, token)
		reply, err := http.ReadResponse(from, nil)
		if err != nil || reply.StatusCode != http.StatusAccepted {
			t.Fatalf("after a pause: %v %v", reply, err)
		}
		_ = reply.Body.Close()
		time.Sleep(200 * time.Millisecond) // longer than the canvas server keeps an idle connection
	}
}

// A phone that moves from Wi-Fi to cellular leaves its page's stream on a path that went without a word: nothing more comes from
// it, and no end either, and the kernel gives up on it only after goneAfter. Three such moves in a row must not lock a share link
// out: once those pages answered none of three pings, a newer page of the token gets in, while a page that still answers keeps
// its stream, and so does a page that never opened a connection beside it.
func TestPagesWhosePathWentDoNotLockTheirLinkOut(t *testing.T) {
	c, s, at := startWith(t, func(c *canvas, s *server) { c.most, s.ping = 4, 400*time.Millisecond })
	admitted := func(what string) *page { // the page asks again on a 429, as review/canvas does: within a few pings, not goneAfter
		began := time.Now()
		for {
			p, status := try(t, at)
			if p != nil {
				return p
			}
			if status != http.StatusTooManyRequests || time.Since(began) > 10*s.pings() {
				t.Fatalf("%s: %d after %v", what, status, time.Since(began).Round(time.Millisecond))
			}
			time.Sleep(100 * time.Millisecond)
		}
	}
	here := open(t, at) // the person's other tab: it answers every ping, as a browser does by itself
	here.run(false)
	var went []string
	for range 3 {
		p := open(t, at)
		p.dial(p.hello.Viewer, token, true) // and then the path goes: the test neither reads nor answers nor closes again
		went = append(went, p.hello.Viewer)
	}
	if _, status := try(t, at); status != http.StatusTooManyRequests {
		t.Fatalf("the canvas server let in %d streams of one token (%d)", c.most+1, status)
	}
	admitted("a page of the token after three paths went")
	time.Sleep(4 * s.pings())          // every page that went is past three pings now
	quiet := admitted("one more page") // its network allows no connection beside the stream: the edge cannot tell it went
	for _, id := range went {
		if _, ok := s.viewers.Load(id); ok {
			t.Errorf("page %s that answers nothing still holds its stream", id)
		}
	}
	if _, ok := s.viewers.Load(here.hello.Viewer); !ok {
		t.Error("the page that answers lost its stream")
	}
	time.Sleep(4 * s.pings())
	admitted("the fourth stream")
	if _, ok := s.viewers.Load(quiet.hello.Viewer); !ok {
		t.Error("a page with its stream only lost it")
	}
}

func TestAFloodEndsNoPage(t *testing.T) {
	_, s, at := start(t)
	p := open(t, at)
	s.mu.Lock()
	for k, h := range s.conns {
		if !h.trusted {
			t.Error("a page with a token is not trusted")
		}
		h.since = h.since.Add(-time.Hour)
		_ = k
	}
	s.mu.Unlock()
	for range maxConns + 20 {
		c, err := net.Dial("tcp", at)
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = c.Close() })
	}
	eventually(t, "the flood to fill it", func() bool { s.mu.Lock(); defer s.mu.Unlock(); return len(s.conns) == maxConns })
	s.mu.Lock()
	for _, h := range s.conns {
		h.since = h.since.Add(-2 * time.Second)
	}
	s.mu.Unlock()
	if k := p.dial(p.hello.Viewer, token, true); k == nil {
		t.Fatal("a full edge let no page's connection in")
	}
	eventually(t, "the page's connection", func() bool { _, ok := s.viewers.Load(p.hello.Viewer); return ok })
}

func TestAFrameAPageDoesNotSendEndsItsConnection(t *testing.T) {
	for name, frame := range map[string][]byte{
		"unmasked": {0x82, 1, 0}, "in parts": {0x02, 0x81, 0, 0, 0, 0, 0}, "huge": {0x82, 0xff, 0, 0, 0, 0, 1, 0, 0, 0},
		"past the limit": {0x82, 0xfe, 0xff, 0xff}, "unknown": {0x83, 0x80, 0, 0, 0, 0},
	} {
		k := &socket{from: bufio.NewReader(bytes.NewReader(frame))}
		if _, err := k.next(); err == nil {
			t.Errorf("%s: taken", name)
		}
	}
}

// What a page has its pictures beside is pictures, calls and its scene (which the sender schedules, feedwire.go): anything else
// would stand in the one stream's queue and hold up every device.
func TestAPageIsSentPicturesCallsAndScenesOnly(t *testing.T) {
	for target, want := range map[string][2]bool{
		"/v1/stream?d=a:frames+calls,b:frames&tiles=1":   {true, true},
		"/v1/stream?d=a:frames%2Bcalls&tiles=1":          {true, true},
		"/v1/stream?d=a&tiles=1":                         {true, true},
		"/v1/stream?d=a:frames,b:frames%2Bscene&tiles=1": {true, true},
		"/v1/stream?d=a:frames,b:frames%2Blogs&tiles=1":  {true, false},
		"/v1/stream?d=a:frames+logs":                     {false, true}, // not a page's of this edge: as it is
		"/v1/stream?tiles=1&d=a:logs":                    {true, false},
	} {
		if tiles, known := takesTiles("GET " + target + " HTTP/1.1"); tiles != want[0] || known != want[1] {
			t.Errorf("%s: %v %v, want %v", target, tiles, known, want)
		}
	}
	_, _, at := start(t)
	reply, err := http.Get("http://" + at + "/v1/stream?d=phone:logs&tiles=1") //nolint:noctx // a test's
	if err != nil {
		t.Fatal(err)
	}
	_ = reply.Body.Close()
	if reply.StatusCode != http.StatusBadRequest {
		t.Errorf("status %d, want 400", reply.StatusCode)
	}
}

// When the connections beside the stream end, the rest of a frame goes over the stream. What went before over them may
// never have come, so the frame is whole on the page only once every part of it came over the stream.
func TestOverTheStreamAFrameIsShownOnceAllOfItCameThere(t *testing.T) {
	now := time.Now()
	g := &grid{}
	noisy := func(size image.Point, rows int) []byte { // grey, with noise in its first rows
		m := image.NewRGBA(image.Rectangle{Max: size})
		for i := range m.Pix {
			if m.Pix[i] = 128; i/4/size.X < rows {
				m.Pix[i] = byte(rand.IntN(256))
			}
		}
		var out bytes.Buffer
		_ = jpeg.Encode(&out, m, &jpeg.Options{Quality: 90})
		return out.Bytes()
	}
	phone := image.Pt(402, 874)
	frame := func(body []byte, budget float64) []*strip {
		t.Helper()
		if _, err := g.show(body, now); err != nil {
			t.Fatal(err)
		}
		var out []*strip
		for len(out) < 400 {
			if u, in := g.due(now); u != beside || in != 0 {
				break
			}
			p := g.take(room{now, packetLimit, budget, 1 << 10})
			if p == nil {
				break
			}
			s, _ := p.of.(*strip)
			out = append(out, s)
		}
		if len(out) < 2 {
			t.Fatalf("a frame of %d parts", len(out))
		}
		return out
	}
	read := func(parts []*strip) {
		for _, s := range parts {
			s.read()
		}
	}
	small := frame(noisy(phone, 150), 40<<10)
	read(small)
	if g.shown != small[0].seq {
		t.Fatalf("all of frame %d came over the stream, and the edge says the page shows %d", small[0].seq, g.shown)
	}
	whole := frame(noisy(phone, 874), 40<<10) // soft: sharper strips of it go too
	if len(whole) <= len(small) {
		t.Fatalf("frames of %d and then %d parts", len(small), len(whole))
	}
	sharper := g.sharper(packetLimit, 1<<20)
	if sharper == nil || sharper.seq != whole[0].seq {
		t.Fatalf("no sharper strip of frame %d: %+v", whole[0].seq, sharper)
	}
	read(whole[1 : len(whole)-1]) // the first went beside the stream, the rest over it
	sharper.read()                // it says nothing of the frame
	whole[len(whole)-1].read()
	if g.shown != small[0].seq {
		t.Fatalf("the page lacks a part of frame %d, and the edge says it shows frame %d", whole[0].seq, g.shown)
	}
	g.lost(&parcel{of: whole[0]})
	if p := g.take(room{now, packetLimit, 1 << 20, 1 << 10}); p == nil || p.of != whole[0] {
		t.Fatal("the part that never came does not go again")
	}
	whole[0].read()
	if g.shown != whole[0].seq {
		t.Fatalf("every part of frame %d came over the stream, and the edge says the page shows %d", whole[0].seq, g.shown)
	}
	older, newer := frame(noisy(phone, 874), 1<<20), frame(noisy(phone, 874), 1<<20)
	older[0].read() // an older frame's part, over the stream: it says nothing of the newer frame
	read(newer[1:])
	if g.shown != whole[0].seq {
		t.Fatalf("the page lacks a part of frame %d, and the edge says it shows frame %d", newer[0].seq, g.shown)
	}
	if fresh, err := g.show(noisy(image.Pt(200, 300), 300), now); err != nil || !fresh { // a screen anew
		t.Fatalf("fresh %v, %v", fresh, err)
	}
	read(newer) // of the screen before: they say nothing of this one
	if g.shown != 0 {
		t.Fatalf("a part of the screen before says the page shows frame %d of this one", g.shown)
	}
}

// A coarse tile at the screen's right or bottom edge stands for cells past it. Left black, that part of the tile bled
// into the cells the page draws from it (one 240 red came out 218 at x 387 of a 402 wide screen).
func TestACoarseTileAtTheEdgeIsTheScreenAllOver(t *testing.T) {
	g := &grid{}
	red := color.RGBA{240, 90, 90, 255}
	if _, err := g.show(picture(red, image.Rect(0, 0, 402, 874)), time.Now()); err != nil {
		t.Fatal(err)
	}
	for level, d := range details() {
		if d.span == 1 {
			continue
		}
		edge := image.Pt((g.cols-1)/d.span*d.span, (g.rows-1)/d.span*d.span) // the last tile of the screen, on both edges
		m := g.strip([]image.Point{edge}, d.span)
		for y := range cellSize {
			for x := range cellSize {
				if got := m.RGBAAt(x, y); max(got.R, red.R)-min(got.R, red.R) > 12 || got.A != 255 {
					t.Fatalf("level %d (span %d): the tile at %v holds %v at %d,%d", level, d.span, edge, got, x, y)
				}
			}
		}
		if raw, err := jpeg.Decode(bytes.NewReader(encodeTiles(m, d.quality))); err != nil {
			t.Fatal(err)
		} else if got := color.RGBAModel.Convert(raw.At(0, 0)).(color.RGBA); max(got.R, red.R)-min(got.R, red.R) > 12 {
			t.Fatalf("level %d: the tile comes as %v", level, got)
		}
	}
}

// Parts lost after the screen changed size are of the screen before: their tiles are of its cells, and none goes again.
func TestALostPartOfTheScreenBeforeGoesNoMore(t *testing.T) {
	now := time.Now()
	g := &grid{}
	frame := func(body []byte) []*parcel {
		t.Helper()
		if _, err := g.show(body, now); err != nil {
			t.Fatal(err)
		}
		var out []*parcel
		for range 400 {
			if u, in := g.due(now); u != beside || in != 0 {
				break
			}
			p := g.take(room{now, packetLimit, 1 << 20, 1 << 10})
			if p == nil {
				break
			}
			out = append(out, p)
		}
		if len(out) < 2 {
			t.Fatalf("a frame of %d parts", len(out))
		}
		return out
	}
	older, newest := frame(noise()), frame(noise()) // both cut against no frame the page shows
	m := image.NewRGBA(image.Rect(0, 0, 200, 300))
	for i := range m.Pix {
		m.Pix[i] = byte(i * 7)
	}
	var small bytes.Buffer
	_ = jpeg.Encode(&small, m, &jpeg.Options{Quality: 90})
	if fresh, err := g.show(small.Bytes(), now); err != nil || !fresh {
		t.Fatalf("fresh %v, %v", fresh, err)
	}
	old := map[*strip]bool{older[1].of.(*strip): true, newest[1].of.(*strip): true}
	g.lost(older[1])  // an older frame's: a newer one went
	g.lost(newest[1]) // the newest frame's: it went with the rest of its frame once
	for range 400 {
		if u, in := g.due(now); u != beside || in != 0 {
			break
		}
		p := g.take(room{now, packetLimit, 1 << 20, 1 << 10})
		if p == nil {
			break
		}
		if s, _ := p.of.(*strip); old[s] {
			t.Fatalf("a part of the screen before went again on the new one (seq %d, the screen before ends at %d)", s.seq, g.since)
		}
	}
	if g.shown != 0 || g.sent <= g.since {
		t.Fatalf("the new screen's frame did not go: sent %d shown %d", g.sent, g.shown)
	}
}
