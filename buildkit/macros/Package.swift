// swift-tools-version:6.0
// Host-side (Linux) stand-ins for the macro plugins that ship only inside Xcode's toolchain.
// Each executable's name must equal the module named in the SDK's #externalMacro(module:type:), and it
// must provide every type the SDK names, so a macro that is not implemented fails with our own
// diagnostic instead of "type could not be found".
import PackageDescription

let syntax: [Target.Dependency] = [
    "FLMacroSupport",
    .product(name: "SwiftSyntax", package: "swift-syntax"),
    .product(name: "SwiftSyntaxBuilder", package: "swift-syntax"),
    .product(name: "SwiftSyntaxMacros", package: "swift-syntax"),
    .product(name: "SwiftDiagnostics", package: "swift-syntax"),
    .product(name: "SwiftCompilerPlugin", package: "swift-syntax"),
    .product(name: "SwiftOperators", package: "swift-syntax"),
]

let package = Package(
    name: "FLMacroStandins",
    platforms: [.macOS(.v13)],
    dependencies: [.package(url: "https://github.com/swiftlang/swift-syntax.git", exact: "604.0.0")],
    targets: [
        .target(name: "FLMacroSupport", dependencies: [
            .product(name: "SwiftSyntax", package: "swift-syntax"),
            .product(name: "SwiftSyntaxMacros", package: "swift-syntax"),
            .product(name: "SwiftDiagnostics", package: "swift-syntax"),
        ]),
        .executableTarget(name: "AppIntentsMacros", dependencies: syntax),
        .executableTarget(name: "PreviewsMacros", dependencies: syntax),
        // swift-foundation's macros in their Darwin configuration (see Sources/FoundationMacros/Plugin.swift).
        .executableTarget(name: "FoundationMacros", dependencies: syntax, exclude: ["LICENSE.txt"],
                          swiftSettings: [.define("FOUNDATION_FRAMEWORK")]),
        .executableTarget(name: "SwiftDataMacros", dependencies: syntax),
        .executableTarget(name: "SwiftUIMacros", dependencies: syntax),
        // #Rule is made of a #Predicate, so this one has FoundationMacros/PredicateMacro.swift too; setup.sh puts the copy there.
        .executableTarget(name: "TipKitMacros", dependencies: syntax, swiftSettings: [.define("FOUNDATION_FRAMEWORK")]),
        .executableTarget(name: "FoundationModelsMacros", dependencies: syntax),
    ]
)
