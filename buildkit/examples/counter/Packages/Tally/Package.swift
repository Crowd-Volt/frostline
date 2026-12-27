// swift-tools-version: 5.9
import PackageDescription

#if os(Linux)
let sources = "Sources/OnLinux"      // not there: an app for iOS needs the package as a Mac sees it
#else
let sources = "Sources/Tally"
#endif

let package = Package(
    name: "Tally",
    platforms: [.iOS(.v17)],
    products: [.library(name: "Tally", targets: ["Tally"])],
    targets: [.target(name: "Tally", path: sources, resources: [.process("steps.json")])]
)
