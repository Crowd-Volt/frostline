package render

import (
	"encoding/json"
	"fmt"
	"io"
	"strconv"
	"strings"
	"text/tabwriter"

	"frostline/domain/nextstep"
	"frostline/domain/observe"
)

type lookText struct {
	Verdict string `json:"verdict"`
	nextstep.Said
	WebGLNote   string                   `json:"webgl_note"`
	LabelsNote  string                   `json:"labels_note"`
	TreeNote    string                   `json:"tree_note"`
	TreeNext    string                   `json:"tree_next"`
	TreeHint    string                   `json:"tree_hint"`
	ImageReason string                   `json:"image_reason"`
	Image       json.RawMessage          `json:"image_b64"`
	InlinePNG   json.RawMessage          `json:"png_b64"`
	SystemAlert json.RawMessage          `json:"system_alert"`
	SystemSheet *observe.SystemSheet     `json:"system_sheet"`
	Missing     []observe.MissingService `json:"services_missing"`
	// Total is nil for a look that did not read the tree (--labels 0): the count is unknown, not zero.
	Total         *int                `json:"labels_total"`
	RowsTotal     *int                `json:"rows_total"`
	Labels        []observe.LabelRow  `json:"labels"`
	Rows          []observe.PublicRow `json:"rows"`
	URLSchemes    []string            `json:"url_schemes"`
	FixtureRoutes []string            `json:"fixture_routes"`
	TreeOr        []string            `json:"tree_or"`
}

// Look writes a look's labels reply as the text a terminal reads. It reads the reply object itself, the one --json
// prints, so the two cannot disagree.
func Look(w io.Writer, reply []byte) error {
	var r lookText
	if err := json.Unmarshal(reply, &r); err != nil {
		return fmt.Errorf("read the look reply: %w", err)
	}
	var page strings.Builder
	fmt.Fprintln(&page, r.header())
	for _, line := range r.Lines() {
		fmt.Fprintln(&page, line)
	}
	if r.WebGLNote != "" {
		fmt.Fprintln(&page, "  "+r.WebGLNote)
	}
	for _, m := range r.Missing {
		fmt.Fprintln(&page, "  "+m.Line())
	}
	if r.Image != nil || r.InlinePNG != nil {
		line := "  Inline image available with --json"
		if r.ImageReason == "sparse-tree" { // the other reasons are the header
			line += " (the screen has few labels)"
		}
		fmt.Fprintln(&page, line)
	}
	// The quotes keep a label apart from its role: `button "Sign in"`.
	table := tabwriter.NewWriter(&page, 0, 0, 2, ' ', 0)
	for i := range r.Labels {
		row := &r.Labels[i]
		_, _ = fmt.Fprintf(table, "  %g,%g\t%s\t%s\n", row.X, row.Y, row.Role, strconv.QuoteToGraphic(row.Label)) // Flush reports it
	}
	if err := table.Flush(); err != nil {
		return fmt.Errorf("align the look labels: %w", err)
	}
	for _, row := range r.Rows {
		text := row.Description
		if row.Label != nil {
			text = strconv.QuoteToGraphic(*row.Label)
		}
		fmt.Fprintf(&page, "  %s [%s] %s (%g,%g)\n", row.Ref, row.Role, text, row.Center[0], row.Center[1])
	}
	if r.LabelsNote != "" {
		fmt.Fprintln(&page, "  "+r.LabelsNote)
	}
	if r.TreeNote != "" {
		fmt.Fprintln(&page, "  "+r.TreeNote)
		for _, line := range (nextstep.Said{Next: r.TreeNext, Hint: r.TreeHint, Or: r.TreeOr}).Lines() {
			fmt.Fprintln(&page, line)
		}
	}
	if len(r.URLSchemes) > 0 {
		fmt.Fprintln(&page, "  URL schemes  "+observe.TerminalText(strings.Join(r.URLSchemes, ", ")))
		for _, route := range r.FixtureRoutes {
			fmt.Fprintln(&page, "  Fixture  "+observe.TerminalText(route))
		}
	}
	if _, err := io.WriteString(w, page.String()); err != nil {
		return fmt.Errorf("write the look: %w", err)
	}
	return nil
}

// header is what is true of the screen: what is wrong with it, else how much there is to read.
func (r *lookText) header() string {
	count := r.RowsTotal
	if count == nil {
		count = r.Total
	}
	var head string
	switch {
	case r.SystemAlert != nil:
		head = "A system alert is showing"
	case r.SystemSheet != nil:
		head = r.SystemSheet.Name + " asks, in a sheet of iOS's own above the app"
	case r.Verdict == "blank":
		head = "The screen looks blank"
	case count == nil:
		head = "Screen: labels not read"
	case *count == 1:
		head = "Screen: 1 label"
	default:
		head = fmt.Sprintf("Screen: %d labels", *count)
	}
	if r.Verdict == "unchanged" {
		head += ", unchanged since the last look"
	}
	return head
}
