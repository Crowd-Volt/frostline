// Stand-in for Xcode's PreviewsMacros plugin (SwiftUI/UIKit/WidgetKit `#Preview`).
// Xcode's expansion registers the preview with the previews system; previews never run in a
// Frostline build, so every #Preview expands to no declarations. The preview body is not type-checked
// (Xcode's expansion type-checks it), so an error inside a #Preview body is not reported here.
import SwiftCompilerPlugin
import SwiftSyntax
import SwiftSyntaxMacros

public struct SwiftUIView: DeclarationMacro {
    public static func expansion(of node: some FreestandingMacroExpansionSyntax,
                                 in context: some MacroExpansionContext) throws -> [DeclSyntax] { [] }
}

public struct KitViewMacro: DeclarationMacro {
    public static func expansion(of node: some FreestandingMacroExpansionSyntax,
                                 in context: some MacroExpansionContext) throws -> [DeclSyntax] { [] }
}

/// A preview with arguments, and one of several views (iOS 26 and 27)
public struct PreviewCommonGroup: DeclarationMacro {
    public static func expansion(of node: some FreestandingMacroExpansionSyntax,
                                 in context: some MacroExpansionContext) throws -> [DeclSyntax] { [] }
}

public struct SwiftUIViewGroup_1: DeclarationMacro {
    public static func expansion(of node: some FreestandingMacroExpansionSyntax,
                                 in context: some MacroExpansionContext) throws -> [DeclSyntax] { [] }
}

public struct Common: DeclarationMacro {
    public static func expansion(of node: some FreestandingMacroExpansionSyntax,
                                 in context: some MacroExpansionContext) throws -> [DeclSyntax] { [] }
}

// SwiftUI's `@Previewable` (`@attached(peer) macro Previewable()`, iOS 17) marks a variable inside a #Preview body; Xcode's
// #Preview expansion turns it into the preview's state. Every #Preview expands to nothing here, so it adds no peers. The
// compiler still asks the plugin for its type when it checks the body (library code, `-parse-as-library`).
public struct Previewable: PeerMacro {
    public static func expansion(of node: AttributeSyntax, providingPeersOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [DeclSyntax] {
        // As SwiftUI's own macro: only a variable inside a #Preview body.
        let inPreview = context.lexicalContext.contains { syntax in
            if let e = syntax.as(MacroExpansionExprSyntax.self) { return e.macroName.text == "Preview" }
            if let d = syntax.as(MacroExpansionDeclSyntax.self) { return d.macroName.text == "Preview" }
            return false
        }
        if !inPreview {
            throw MacroExpansionErrorMessage("'@Previewable' can only be applied to a variable declaration inside of a #Preview")
        }
        return []
    }
}

@main
struct PreviewsMacrosPlugin: CompilerPlugin {
    let providingMacros: [Macro.Type] = [SwiftUIView.self, KitViewMacro.self, Common.self, PreviewCommonGroup.self, SwiftUIViewGroup_1.self, Previewable.self]
}
