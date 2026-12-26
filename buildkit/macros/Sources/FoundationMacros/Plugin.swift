// FoundationMacros for Apple-platform code built on Linux.
//
// PredicateMacro.swift and BundleMacro.swift are copied unchanged from swift-foundation
// (swiftlang/swift-foundation, tag swift-6.3.3-RELEASE, Apache-2.0, see LICENSE.txt). The Linux
// toolchain ships the same sources built for swift-corelibs Foundation, so #Predicate and #Expression
// expand to `FoundationEssentials.Predicate`, which the iOS SDK does not have. Built here with
// FOUNDATION_FRAMEWORK (as Apple's Foundation build does) they expand to `Foundation.Predicate`.
// Loaded with -load-plugin-executable, it takes precedence over the toolchain's plugin.
import SwiftCompilerPlugin
import SwiftSyntaxMacros

@main
struct FoundationMacrosPlugin: CompilerPlugin {
    var providingMacros: [Macro.Type] = [
        PredicateMacro.self,
        ExpressionMacro.self,
        BundleMacro.self,
    ]
}
