// swift-tools-version:5.9
import PackageDescription

let package = Package(
    name: "Shades", platforms: [.iOS(.v17)], products: [.library(name: "Shades", targets: ["Shades"])],
    targets: [.target(name: "Shades", resources: [.process("Binary.metal")])]
)
