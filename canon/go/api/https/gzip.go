package https

import (
	"compress/flate"
	"compress/gzip"
	"errors"
	"fmt"
	"io"
	"net/http"
	"sync"
)

// encodingGzip is the one Content-Encoding a blob PUT may carry. The body is the gzip stream of exactly the bytes the
// Content-Range span names: Content-Range and the durable offset count decoded bytes, Content-Length counts the stream.
const encodingGzip = "gzip"

// gzipSlack is how far past the decoded size a gzip stream may run (stored blocks and the member header and trailer). A
// client sends gzip only when the stream is smaller than the bytes, so this only bounds a hostile one.
const gzipSlack = 1 << 10

var (
	errBodySpan  = errors.New("the body must be the Content-Range span, at most 8 MiB")
	errOversize  = errors.New("the gzip body decodes to more than the Content-Range span")
	errUndersize = errors.New("the gzip body decodes to less than the Content-Range span")
)

// uploadBodySize checks a PUT's framing against its span of n decoded bytes and returns the most request-body bytes to
// read: n for a plain body, which must be exactly n long, or the declared length of a gzip stream. A gzip stream must state
// its length and may not be a zero-byte span or larger than n plus gzipSlack, so the bytes read from the connection are
// bounded before anything is decoded.
func uploadBodySize(r *http.Request, n int64) (int64, error) {
	if n > MaxBlobRequest {
		return 0, errBodySpan
	}
	switch r.Header.Get("Content-Encoding") {
	case "":
		if r.ContentLength != n {
			return 0, errBodySpan
		}
		return n, nil
	case encodingGzip:
		if n == 0 || r.ContentLength <= 0 || r.ContentLength > n+gzipSlack {
			return 0, errBodySpan
		}
		return r.ContentLength, nil
	default:
		return 0, fmt.Errorf("unsupported Content-Encoding %q", r.Header.Get("Content-Encoding"))
	}
}

// decoder gunzips a request body into exactly remaining bytes. It never hands the store a byte past the span, and a
// stream that ends short or runs long is remembered as the client's fault (failure), not as a stalled connection.
//
// The checksum and any trailing member are checked only after the span's last byte, so a stream that is bad at its end has
// already given the store the whole span: the store may keep it as a durable prefix in the member's own store, and the
// blob's final sha-256 check, not this decoder, is what stops it from ever being committed. The client sees a protocol
// refusal and re-reads the blob's state before it continues.
type decoder struct {
	src       io.Reader
	gz        *gzip.Reader
	err       error
	mu        sync.Mutex
	remaining int64
}

func (d *decoder) Read(p []byte) (int, error) {
	d.mu.Lock()
	defer d.mu.Unlock()
	if d.err != nil {
		return 0, d.err
	}
	if d.gz == nil {
		gz, err := gzip.NewReader(d.src)
		if err != nil {
			return 0, d.fail(err)
		}
		d.gz = gz
	}
	if d.remaining == 0 {
		// The span is complete: the stream must end here, with its checksum verified.
		var probe [1]byte
		n, err := d.gz.Read(probe[:])
		switch {
		case n > 0:
			return 0, d.fail(errOversize)
		case errors.Is(err, io.EOF):
			d.err = io.EOF
			return 0, io.EOF
		default:
			return 0, d.fail(err)
		}
	}
	p = p[:min(int64(len(p)), d.remaining)]
	n, err := d.gz.Read(p)
	d.remaining -= int64(n)
	switch {
	case errors.Is(err, io.EOF) && d.remaining > 0:
		return n, d.fail(errUndersize)
	case errors.Is(err, io.EOF):
		// The stream ended exactly on the span; the next Read probes for trailing members.
		err = nil
	case err != nil:
		return n, d.fail(err)
	}
	return n, err
}

// fail records why the stream is unusable.
func (d *decoder) fail(err error) error {
	d.err = fmt.Errorf("https: gzip body: %w", err)
	return d.err
}

// clientFault reports whether err says the bytes themselves are not the stream the request promised, as opposed to a
// connection that stalled or a handler that stopped reading.
func clientFault(err error) bool {
	var corrupt flate.CorruptInputError
	return errors.Is(err, errOversize) || errors.Is(err, errUndersize) || errors.Is(err, gzip.ErrHeader) ||
		errors.Is(err, gzip.ErrChecksum) || errors.Is(err, io.ErrUnexpectedEOF) || errors.As(err, &corrupt)
}

// failure is the decode error that blames the client's bytes, or nil.
func (d *decoder) failure() error {
	d.mu.Lock()
	defer d.mu.Unlock()
	if d.err == nil || errors.Is(d.err, io.EOF) || !clientFault(d.err) {
		return nil
	}
	return d.err
}
