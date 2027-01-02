package callerio

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"mime"
	"net/http"
	"net/url"
	"os"
	"path"
	"path/filepath"
	"strings"
	"time"

	"frostline/schema"
)

// `frostline app add https://…`: a build that a build service or a CI job put behind a link. It is fetched here, as the caller, into a folder of its
// own and is from then on a file the caller named; the folder goes with the call. The link may hold a signature, so no message repeats more of it
// than its host and the file's name, and the box never sees it.

const (
	linkMost   = 4 << 30
	linkWait   = 30 * time.Minute
	linkAnswer = time.Minute
	tarMagicAt = 257
)

func isLink(source string) bool {
	return strings.HasPrefix(source, "https://") || strings.HasPrefix(source, "http://")
}

// fetchSource puts the build behind an add's link in the place of the link.
func (t *Transfer) fetchSource(ctx context.Context, args schema.RawArgs) error {
	var source string
	if _ = json.Unmarshal(args["source"], &source); !isLink(source) {
		return nil
	}
	if t.folders != nil { // an agent's tool sends what lies in its session's folders, and asks nothing of the network for it
		return &InputRefusal{Message: "this tool adds an app from your folders, not from a link: download the build first"}
	}
	file, err := t.fetch(ctx, source)
	if err != nil {
		return err
	}
	args["source"], err = json.Marshal(file)
	return err //nolint:wrapcheck // a string always encodes
}

func (t *Transfer) fetch(ctx context.Context, link string) (string, error) {
	ctx, cancel := context.WithTimeout(ctx, linkWait)
	defer cancel()
	from, err := url.Parse(link)
	if err != nil || from.Host == "" {
		return "", &InputRefusal{Message: "the link to the build cannot be read"}
	}
	refuse := func(format string, more ...any) error {
		return &InputRefusal{Message: "the build at " + from.Hostname() + " " + fmt.Sprintf(format, more...)}
	}
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, link, http.NoBody)
	if err != nil {
		return "", refuse("has a link that cannot be read")
	}
	request.Header.Set("User-Agent", "frostline")
	transport, _ := http.DefaultTransport.(*http.Transport)
	transport = transport.Clone()
	transport.ResponseHeaderTimeout = linkAnswer
	defer transport.CloseIdleConnections()
	client := http.Client{Transport: transport, CheckRedirect: func(next *http.Request, via []*http.Request) error {
		if len(via) >= 10 || next.URL.Scheme != "https" && via[0].URL.Scheme == "https" {
			return errInputType
		}
		return nil
	}}
	answer, err := client.Do(request) //nolint:gosec // the caller's own link, fetched as the caller
	if err != nil {
		var asked *url.Error
		if errors.As(err, &asked) {
			err = asked.Err // without the link
		}
		return "", refuse("could not be fetched: %v", err)
	}
	defer func() { _ = answer.Body.Close() }()
	switch {
	case answer.StatusCode == http.StatusUnauthorized || answer.StatusCode == http.StatusForbidden || answer.StatusCode == http.StatusNotFound:
		return "", refuse("is not there for everybody (%s): a link may have run out, and a build behind a login is downloaded first "+
			"(eas build:download, gh run download), then added as a file", answer.Status)
	case answer.StatusCode != http.StatusOK:
		return "", refuse("could not be fetched: the server said %s", answer.Status)
	case answer.ContentLength > linkMost:
		return "", refuse("is larger than %d GB", linkMost>>30)
	}
	head := make([]byte, 512)
	n, err := io.ReadFull(answer.Body, head)
	if err != nil && !errors.Is(err, io.ErrUnexpectedEOF) && !errors.Is(err, io.EOF) {
		return "", refuse("broke off: %v", err)
	}
	head = head[:n]
	ending := archiveEnding(head)
	if ending == "" {
		return "", refuse("is %s, not a build: copy the link of the file itself (a .zip, .tar.gz or .ipa)", map[bool]string{true: "a web page", false: "another kind of file"}[bytes.HasPrefix(bytes.TrimSpace(head), []byte("<"))])
	}
	folder, err := os.MkdirTemp("", "frostline-add-")
	if err != nil {
		return "", fmt.Errorf("make a folder for the download: %w", err)
	}
	t.cleanups = append(t.cleanups, func() { _ = os.RemoveAll(folder) })
	target := filepath.Join(folder, linkName(answer, ending))
	file, err := os.CreateTemp(folder, "part-*")
	if err != nil {
		return "", fmt.Errorf("make a file for the download: %w", err)
	}
	size, err := io.Copy(file, io.LimitReader(io.MultiReader(bytes.NewReader(head), answer.Body), linkMost+1))
	if err = errors.Join(err, file.Close()); err != nil {
		return "", refuse("broke off after %d MB: %v", size>>20, err)
	}
	if size > linkMost {
		return "", refuse("is larger than %d GB", linkMost>>30)
	}
	// An add knows an unchanged build by its size, time and ends. A download's own time is always new: the server's is taken, or none.
	when, err := http.ParseTime(answer.Header.Get("Last-Modified"))
	if err != nil {
		when = time.Unix(0, 0)
	}
	if err := errors.Join(os.Chtimes(file.Name(), when, when), os.Rename(file.Name(), target)); err != nil {
		return "", fmt.Errorf("name the download: %w", err)
	}
	return target, nil
}

// archiveEnding is what a file is by its first bytes, as the ending of a name; "" for what is no archive.
func archiveEnding(head []byte) string {
	switch {
	case bytes.HasPrefix(head, []byte("PK\x03\x04")):
		return ".zip"
	case bytes.HasPrefix(head, []byte{0x1f, 0x8b}):
		return ".tar.gz"
	case len(head) > tarMagicAt && bytes.HasPrefix(head[tarMagicAt:], []byte("ustar")):
		return ".tar"
	}
	return ""
}

// linkName is the file's name as the server gives it, or as the address it came from ends, with the ending that it has in truth.
func linkName(answer *http.Response, ending string) string {
	name := path.Base(answer.Request.URL.Path)
	if _, more, err := mime.ParseMediaType(answer.Header.Get("Content-Disposition")); err == nil && more["filename"] != "" {
		name = path.Base(more["filename"])
	}
	name = strings.Map(func(r rune) rune {
		if r < ' ' || r == '/' || r == '\\' || r == 0x7f {
			return -1
		}
		return r
	}, name)
	name = strings.TrimLeft(name, ".")
	if len(name) > 120 || name == "" {
		name = "build"
	}
	lower := strings.ToLower(name)
	for _, known := range map[string][]string{".zip": {".zip", ".ipa"}, ".tar.gz": {".tar.gz", ".tgz"}, ".tar": {".tar"}}[ending] {
		if strings.HasSuffix(lower, known) {
			return name
		}
	}
	return name + ending
}
