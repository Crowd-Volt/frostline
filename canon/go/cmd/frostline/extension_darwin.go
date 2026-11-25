package main

func runExtension(_ *extensionCall) (int, bool) {
	return 0, false
}

func shippedExtension(_, _ string) bool {
	return false
}
