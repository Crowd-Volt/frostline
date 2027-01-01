// @ComputedProperty and @DeferredProperty: a property of an entity whose value comes from a getter of its own.
//
//   @ComputedProperty(title: "Year") var year: Int { 2026 }
//     →  var _year = EntityProperty<Int>(identifier: "year", title: "Year", getter: \Film.year)
//        var $year: EntityProperty<Int> { _year }
//
// Which forms are refused, and in which order they are looked for, is after crates/paron/src/swift/macros/AppIntentsMacros.swift
// of Paron, commit defc047, Copyright (c) 2026 Matin Zadeh Dolatabad, MIT (buildkit/NOTICE).
import FLMacroSupport
import SwiftSyntax
import SwiftSyntaxBuilder
import SwiftSyntaxMacros

public struct EntityPropertyMacro: PeerMacro, AccessorMacro {
    /// The property has its getter already. The compiler asks for both halves, and both look for mistakes, as Xcode's do.
    public static func expansion(of node: AttributeSyntax, providingAccessorsOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [AccessorDeclSyntax] {
        _ = try context.telling(at: declaration) { try OwnGetter(node, declaration, in: context, stored: false) }
        return []
    }

    public static func expansion(of node: AttributeSyntax, providingPeersOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [DeclSyntax] {
        let property = try context.telling(at: declaration) { try OwnGetter(node, declaration, in: context, stored: true) }
        let given = (node.argumentList ?? []).map { $0.with(\.trailingComma, nil).trimmedDescription }
        let arguments = (["identifier: \"\(property.name.text.filter { $0 != "`" })\""] + given + [property.access]).joined(separator: ", ")
        let storage = property.name.prefixed("_")
        return [
            "\(raw: property.inClass ? "let" : "var") \(raw: storage) = EntityProperty<\(property.type)>(\(raw: arguments))",
            "var \(raw: property.name.prefixed("$")): EntityProperty<\(property.type)> {\n    \(raw: storage)\n}",
        ]
    }
}

/// What a property says about its getter, or an error with the words of Xcode's compiler.
private struct OwnGetter {
    let name: TokenSyntax
    let type: TypeSyntax
    /// A class gets a constant, so that it can be `Sendable`.
    let inClass: Bool
    /// The last argument of `EntityProperty`: how to read the value, and to write it where there is a setter.
    let access: String

    /// `stored`: for the half that adds the stored variable, which may not be limited by `@available`.
    init(_ node: AttributeSyntax, _ declaration: some DeclSyntaxProtocol, in context: some MacroExpansionContext, stored: Bool) throws {
        let macro = node.simpleName, deferred = macro == "DeferredProperty"
        guard let variable = declaration.as(VariableDeclSyntax.self) else { throw FLMacroError("\(macro) can only be applied to variable declarations") }
        guard !variable.isLet, let binding = variable.bindings.first else { throw FLMacroError("\(macro) can only be applied to `var` properties") }
        guard let name = binding.identifier else {
            throw FLMacroError("\(macro) error: Unknown failure parsing '\(binding.pattern.trimmedDescription)'")
        }
        guard let type = binding.typeAnnotation?.type.trimmed else { throw FLMacroError("\(macro) error: Unknown failure parsing syntax") }

        let around = context.lexicalContext.first
        let owner = around?.as(StructDeclSyntax.self)?.name.text ?? around?.as(ClassDeclSyntax.self)?.name.text
        if stored, let owner, variable.attributes.has("available") {
            throw FLMacroError("Stored properties cannot be marked potentially unavailable with '@available', move '@available' to \(owner)")
        }

        guard binding.isComputed else { throw FLMacroError("Stored properties are not supported for @\(macro), use @Property") }
        var waits = false, fails = false, writes = false
        if case .accessors(let all)? = binding.accessorBlock?.accessors {
            for one in all where one.accessorSpecifier.tokenKind == .keyword(.get) {
                waits = one.effectSpecifiers?.asyncSpecifier != nil
                fails = one.effectSpecifiers?.throwsClause != nil
            }
            writes = all.contains { $0.accessorSpecifier.tokenKind == .keyword(.set) }
        }
        if deferred, !waits { throw FLMacroError("Synchronous getters are not supported for @\(macro), use @ComputedProperty") }
        if !deferred, waits { throw FLMacroError("Asynchronous getters are not supported for @\(macro), use @DeferredProperty") }
        if !deferred, fails { throw FLMacroError("`get throws` is not supported for @\(macro)") }
        guard let owner else { throw FLMacroError("Internal error in @Unknown: No lexical context found") }

        self.name = name
        self.type = type
        inClass = around?.is(ClassDeclSyntax.self) ?? false
        access = deferred
            ? "asyncGetter: { (entity: Self) in\n        \(fails ? "try await" : "await") entity.\(name.text)\n    }"
            : "\(writes ? "getSetter" : "getter"): \\\(owner).\(name.text)"
    }
}
