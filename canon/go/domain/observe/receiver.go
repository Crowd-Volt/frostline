package observe

// StatusBarClass is the class of the window Frostline's own status bar draws in, which takes a tap in the band as a device's does.
const StatusBarClass = "FSBBandWindow"

// ReceiverName is what a reply calls a view that takes a touch meant for a covered node: Frostline's status bar by what it is
// (its class name tells a caller nothing), any other view by the class the observer wrote.
func ReceiverName(class string) string {
	if class == StatusBarClass {
		return "the status bar"
	}
	return class
}
