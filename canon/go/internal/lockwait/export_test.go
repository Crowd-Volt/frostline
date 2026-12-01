package lockwait

// Stuck is how many given-up waits are still in the kernel (all owners): a test that piled some up waits for this to be 0
// before it ends, so the next test does not start with the budget spent.
func Stuck() int {
	abandoned.Lock()
	defer abandoned.Unlock()
	n := 0
	for _, v := range abandoned.perOwner {
		n += v
	}
	return n
}
