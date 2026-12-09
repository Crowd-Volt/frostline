package extension

// Listed is one public extension the kit ships, as `frostline --help` and `frostline help --all` show it.
type Listed struct {
	Name        string
	Description string
}

// Reserved is a name no extension may take: Resolve finds nothing for it and Shipped lists none.
func Reserved(name string) bool {
	switch name {
	case "context", "control", "dev", "exec", "flb", "job", "project", "push", "recipe", "restart-app", "rn", "svc":
		return true
	default:
		return false
	}
}
