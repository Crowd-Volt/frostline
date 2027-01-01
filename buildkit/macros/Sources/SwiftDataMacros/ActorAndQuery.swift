// @ModelActor and @Query.
import FLMacroSupport
import SwiftSyntax
import SwiftSyntaxBuilder
import SwiftSyntaxMacros

/// @ModelActor: an actor whose executor is a DefaultSerialModelExecutor over a fresh ModelContext.
public struct PersistentModelActorMacro: MemberMacro, ExtensionMacro {
    public static func expansion(of node: AttributeSyntax, providingMembersOf declaration: some DeclGroupSyntax,
                                 conformingTo protocols: [TypeSyntax],
                                 in context: some MacroExpansionContext) throws -> [DeclSyntax] {
        guard let actor = declaration.as(ActorDeclSyntax.self) else {
            throw FLMacroError("@ModelActor can only be applied to an actor")
        }
        let access: String
        switch actor.modifiers.accessLevel {
        case .public?, .open?: access = "public "
        case .package?: access = "package "
        default: access = ""
        }
        return [
            "\(raw: access)nonisolated let modelExecutor: any SwiftData.ModelExecutor",
            "\(raw: access)nonisolated let modelContainer: SwiftData.ModelContainer",
            """
            \(raw: access)init(modelContainer: SwiftData.ModelContainer) {
                let modelContext = ModelContext(modelContainer)
                self.modelExecutor = DefaultSerialModelExecutor(modelContext: modelContext)
                self.modelContainer = modelContainer
            }
            """,
        ]
    }

    public static func expansion(of node: AttributeSyntax, attachedTo declaration: some DeclGroupSyntax,
                                 providingExtensionsOf type: some TypeSyntaxProtocol,
                                 conformingTo protocols: [TypeSyntax],
                                 in context: some MacroExpansionContext) throws -> [ExtensionDeclSyntax] {
        let ext: DeclSyntax = "extension \(type.trimmed): SwiftData.ModelActor {\n}"
        return protocols.isEmpty ? [] : [ext.cast(ExtensionDeclSyntax.self)]
    }
}

/// @Query(...) var name: [Model]: a SwiftUI Query dynamic property in `_name`, read through `name`.
public struct QueryMacro: AccessorMacro, PeerMacro {
    /// The name and the type of the variable, or nothing after a message
    static func parts(_ node: AttributeSyntax, _ declaration: some DeclSyntaxProtocol, in context: some MacroExpansionContext) -> (TokenSyntax, TypeSyntax)? {
        guard let v = declaration.as(VariableDeclSyntax.self) else {
            context.say(node, "@Query can only be applied to a 'var' declaration")
            return nil
        }
        guard v.bindings.count == 1, let b = v.bindings.first else {
            context.say(node, "@Query can only be applied to a 'var' declaration with a simple name")
            return nil
        }
        guard let name = b.identifier else {
            context.say(b, "Expected an identifier for the property")
            return nil
        }
        guard let type = b.typeAnnotation?.type else {
            context.say(b, "Property missing a type annotation")
            return nil
        }
        return (name.trimmed, type)
    }

    public static func expansion(of node: AttributeSyntax, providingAccessorsOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [AccessorDeclSyntax] {
        // Without a type the other half of this macro has said so, and the variable still needs a way to be read.
        let untyped = declaration.as(VariableDeclSyntax.self).flatMap { $0.bindings.count == 1 && $0.bindings.first?.typeAnnotation == nil ? $0.bindings.first?.identifier : nil }
        guard let name = untyped ?? parts(node, declaration, in: context)?.0 else { return [] }
        return [
            """
            get {
                \(raw: name.prefixed("_")).wrappedValue
            }
            """,
        ]
    }

    public static func expansion(of node: AttributeSyntax, providingPeersOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [DeclSyntax] {
        guard let (name, type) = parts(node, declaration, in: context) else { return [] }
        let args = node.argumentList?.trimmedDescription ?? ""
        // The rows of a result in sections are of the type that is named first.
        var element = "\(type.trimmed).Element"
        if let sections = type.as(IdentifierTypeSyntax.self), sections.name.text == "SectionedResults", let first = sections.genericArgumentClause?.arguments.first {
            guard node.argumentList?.contains(where: { $0.label?.text == "sectionBy" }) == true else {
                context.say(type, "'sectionBy:' is required when the result type is 'SectionedResults' \u{2014} use @Query(sort:sectionBy:) var \(name.identifierText): SectionedResults<Element, String>")
                return []
            }
            element = first.argument.trimmedDescription
        }
        return ["private(set) var \(raw: name.prefixed("_")): SwiftData.Query<\(raw: element), \(type.trimmed)> = .init(\(raw: args))"]
    }
}
