// The macros of App Intents. Those that give a type one of Apple's schemas (`@AppIntent(schema:)` and the like) need Apple's list of schemas. It is
// not here, so they end the build and say so.
import FLMacroSupport
import SwiftCompilerPlugin
import SwiftSyntax
import SwiftSyntaxMacros

/// A macro that the SDK names and this plugin has not.
public protocol NotThere: ExtensionMacro {}

extension NotThere {
    public static func expansion(of node: AttributeSyntax, attachedTo declaration: some DeclGroupSyntax,
                                 providingExtensionsOf type: some TypeSyntaxProtocol, conformingTo protocols: [TypeSyntax],
                                 in context: some MacroExpansionContext) throws -> [ExtensionDeclSyntax] {
        let labels = (node.argumentList ?? []).map { ($0.label?.text ?? "_") + ":" }.joined()
        throw FLMacroError.notImplemented("@\(node.simpleName)" + (labels.isEmpty ? "" : "(\(labels))"), module: "AppIntentsMacros")
    }

    /// The other half of some of them. One message is enough.
    public static func expansion(of node: AttributeSyntax, attachedTo declaration: some DeclGroupSyntax,
                                 providingAttributesFor member: some DeclSyntaxProtocol, in context: some MacroExpansionContext) throws -> [AttributeSyntax] { [] }
}

public struct AppIntentMacro: NotThere, MemberAttributeMacro {}
public struct AppEntityMacro: NotThere, MemberAttributeMacro {}
public struct AppEnumMacro: NotThere {}
public struct AssistantIntentMacros: NotThere, MemberAttributeMacro {}
public struct AssistantEntityMacros: NotThere, MemberAttributeMacro {}
public struct AssistantEnumMacros: NotThere {}

public struct ModelDelegationIntentMacro: NotThere, MemberMacro {
    public static func expansion(of node: AttributeSyntax, providingMembersOf declaration: some DeclGroupSyntax,
                                 conformingTo protocols: [TypeSyntax], in context: some MacroExpansionContext) throws -> [DeclSyntax] { [] }
}

@main
struct AppIntentsMacrosPlugin: CompilerPlugin {
    let providingMacros: [Macro.Type] = [
        EntityPropertyMacro.self, _UnionValueMacro.self, AppIntentMacro.self, AppEntityMacro.self, AppEnumMacro.self, AssistantIntentMacros.self,
        AssistantEntityMacros.self, AssistantEnumMacros.self, ModelDelegationIntentMacro.self,
    ]
}
