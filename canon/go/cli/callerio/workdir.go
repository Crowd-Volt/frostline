package callerio

import "os"

// SettleWorkingDirectory starts the process from "/" when it cannot search the directory it was started in. A process that runs
// as another account in a member's home (`sudo -u frostline frostline up settings` from a 0750 home, a service-side child, a
// unit with an unreadable WorkingDirectory) meets that in one of two ways: os.Getwd fails with "stat .: permission denied" (the
// environment names $PWD), or it answers with the path and every relative argument then fails with "stat /home/m/settings:
// permission denied" (no $PWD). A relative path cannot be opened from such a directory, so it means nothing there: it is read
// from "/", and an app named by a bare word is still a name. It answers the working directory the process is in then.
func SettleWorkingDirectory() string {
	_, searchErr := os.Stat(".")
	cwd, wdErr := os.Getwd()
	if searchErr == nil && wdErr == nil {
		return cwd
	}
	if os.Chdir("/") == nil {
		_ = os.Setenv("PWD", "/")
	}
	return "/"
}
