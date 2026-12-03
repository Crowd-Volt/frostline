package argparse

// TakeSolo removes the global --solo, stopping at "--" or "exec". (frostline_core._take_solo also looks past exec's own
// value options up to its PROGRAM; exec is removed from the Go front, so stopping at it only fails closed.)
func TakeSolo(argv []string) ([]string, bool) {
	for i, token := range argv {
		if token == "--" || token == "exec" {
			return argv, false
		}
		if token == "--solo" {
			return append(append([]string{}, argv[:i]...), argv[i+1:]...), true
		}
	}
	return argv, false
}
