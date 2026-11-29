package observe

// PublicRow is a row as the caller sees it: the ref, the role, the label or description, the traits and the centre.
type PublicRow struct {
	Label       *string `json:"label,omitempty"`
	Ref         string  `json:"ref"`
	Role        string  `json:"role"`
	Description string  `json:"desc,omitempty"`
	RefTraits
	Center [2]PyFloat `json:"c"`
}

// ProjectRefRows turns the published rows into the rows a caller sees. The rows
// carry the guest's strings unchanged, because the legacy resolver compares them
// exactly, so every row passes through Terminal before anything is printed or
// encoded: no escape sequence or control character leaves in a label, a
// description, a value or a placeholder.
func ProjectRefRows(rows []RefRow) []PublicRow {
	projected := make([]PublicRow, 0, len(rows))
	for i := range rows {
		row := rows[i].Terminal()
		projected = append(projected, PublicRow{RefTraits: row.RefTraits, Ref: row.Ref, Role: row.Role, Label: row.Label,
			Center: [2]PyFloat{PyFloat(row.Center[0]), PyFloat(row.Center[1])}, Description: row.Description})
	}
	return projected
}
