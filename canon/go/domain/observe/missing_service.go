package observe

// MissingService is one service that the app asked for and did not get.
type MissingService struct {
	// Name is the service's, as iOS calls it (com.apple.passd.in-app-payment).
	Name string `json:"name"`
	// By is the framework that the app came by; "" when nothing says it.
	By string `json:"by,omitempty"`
	// Why says why it does not run, or that this iOS has none of that name.
	Why string `json:"why"`
}

// Line is that in words.
func (m MissingService) Line() string {
	by := ""
	if m.By != "" {
		by = " (" + m.By + ")"
	}
	return "the app asked iOS for " + m.Name + by + " and did not get it: " + m.Why
}
