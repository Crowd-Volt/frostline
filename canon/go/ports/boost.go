package ports

// LaunchBoost gives a `--cpus share` device's boot more of the CPU for a few seconds (canon/docs/ARBITER.md "Launch-boost tokens"):
// `up` names the device once its launch has started (a warm claim's device is named by the core's _session when the runtime
// publishes the claim: that `up` answers only once the claimed app is ready), and the boost decides the rest itself (a share
// device, a token from the box, its cap). It returns at once, and never makes `up` wait or fail.
type LaunchBoost interface {
	Begin(device string)
}
