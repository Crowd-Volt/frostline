package https

import (
	"errors"
	"fmt"
	"net/http"
	"strconv"
	"strings"
	"time"
)

// errRange is a Range header the route does not serve: any unit but bytes, more than one range, a suffix range.
var errRange = errors.New("only one range of the form bytes=N- or bytes=N-M is served")

// parseRange reads "bytes=N-" or "bytes=N-M" against a blob of size bytes and returns the first and last byte. A missing
// header is the whole blob. Satisfiability is the caller's: it is first <= last < size.
func parseRange(v string, size int64) (first, last int64, err error) {
	if v == "" {
		return 0, size - 1, nil
	}
	spec, ok := strings.CutPrefix(v, "bytes=")
	lo, hi, cut := strings.Cut(spec, "-")
	if !ok || !cut || lo == "" || strings.ContainsAny(spec, ", ") {
		return 0, 0, errRange
	}
	first, err = strconv.ParseInt(lo, 10, 64)
	if err != nil || first < 0 || strconv.FormatInt(first, 10) != lo {
		return 0, 0, errRange
	}
	if hi == "" {
		return first, size - 1, nil
	}
	last, err = strconv.ParseInt(hi, 10, 64)
	if err != nil || last < first || strconv.FormatInt(last, 10) != hi {
		return 0, 0, errRange
	}
	return first, min(last, size-1), nil
}

// outGet serves a parked output: a committed blob of the serving member's own store, by digest, with one byte range. The
// client resumes an interrupted fetch with a further range and checks the digest itself. A write that makes no progress
// within Limits.Stall ends the answer; the route never reads from the client after its headers.
func (s *Server) outGet(w http.ResponseWriter, r *http.Request, grant Grant) {
	a := s.audited("out", grant, w)
	defer a.finish()
	d, err := ParseDigest(r.PathValue("digest"))
	if err != nil {
		a.deny(KindProtocol, err.Error())
		return
	}
	a.ev.Sha, a.ev.Range = d.String(), r.Header.Get("Range")
	if !s.announced(grant, d) {
		// One answer for a sha never announced to this token, an uploaded input, another token's output and an expired
		// announcement: the route does not say which blobs exist.
		a.deny(KindScope, "this token was not sent that output, or the box no longer offers it")
		return
	}
	f, err := s.cfg.Blobs.Open(r.Context(), d)
	if err != nil {
		var refused *BlobError
		switch {
		case errors.As(err, &refused):
			a.deny(BlobRefusalKind(refused.Refusal), refused.Message)
		case errors.Is(err, ErrBlobMissing):
			a.deny(KindBlobMissing, "the box no longer holds this output")
		case errors.Is(err, ErrScope):
			a.deny(KindScope, "the box refused this account the blob store")
		default:
			s.cfg.Log.ErrorContext(r.Context(), "output open failed", "err", err)
			a.deny(KindUnavailable, "the blob store failed")
		}
		return
	}
	defer func() { _ = f.Close() }()
	info, err := f.Stat()
	if err != nil || !info.Mode().IsRegular() {
		a.deny(KindUnavailable, "the blob store failed")
		return
	}
	size := info.Size()
	first, last, err := parseRange(r.Header.Get("Range"), size)
	if err != nil {
		a.deny(KindProtocol, err.Error())
		return
	}
	h := w.Header()
	h.Set("Accept-Ranges", "bytes")
	h.Set("Content-Type", "application/octet-stream")
	if first >= size {
		h.Set("Content-Range", "bytes */"+strconv.FormatInt(size, 10))
		h.Set(HeaderError, string(KindProtocol))
		a.ev.Outcome = "refused:" + string(KindProtocol)
		w.WriteHeader(http.StatusRequestedRangeNotSatisfiable)
		return
	}
	n := last - first + 1
	h.Set("Content-Length", strconv.FormatInt(n, 10))
	if r.Header.Get("Range") == "" {
		w.WriteHeader(http.StatusOK)
	} else {
		h.Set("Content-Range", fmt.Sprintf("bytes %d-%d/%d", first, last, size))
		w.WriteHeader(http.StatusPartialContent)
	}
	if r.Method == http.MethodHead {
		a.ev.Outcome = "ok"
		return
	}
	sentAll := false
	ctx := r.Context()
	defer func() { // a cut ends the body short of Content-Length: name why
		if !sentAll {
			a.ev.Outcome = cutOutcome(ctx)
		}
	}()
	rc := http.NewResponseController(w)
	buf := make([]byte, min(n, maxChunk))
	for at := first; at <= last; {
		m := int(min(int64(len(buf)), last-at+1))
		got, rerr := f.ReadAt(buf[:m], at)
		if got < m && rerr != nil {
			s.cfg.Log.WarnContext(r.Context(), "output read failed", "err", rerr)
			return // the blob is shorter than it was a moment ago: the body ends short of Content-Length, which the client resumes
		}
		if derr := rc.SetWriteDeadline(time.Now().Add(s.cfg.Limits.Stall)); derr != nil && !errors.Is(derr, http.ErrNotSupported) {
			return
		}
		if r.Context().Err() != nil { // a revoke that woke the last write must not be undone by the deadline above
			return
		}
		if _, werr := w.Write(buf[:m]); werr != nil {
			return
		}
		at += int64(m)
		a.ev.Bytes += int64(m)
	}
	sentAll = true
	a.ev.Outcome = "ok"
}
