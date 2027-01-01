// What Xcode refuses in a @Model class and at the macros beside it, and where its message points.
//
// The rules and the words are after crates/paron/src/swift/macros/SwiftDataMacros.swift of Paron, commit defc047
// (see NOTICE), and match what Xcode's plugin said of fixtures/SwiftMacros/ModelErrors.swift there.
// Copyright (c) 2026 Matin Zadeh Dolatabad, MIT
import FLMacroSupport
import SwiftDiagnostics
import SwiftSyntax
import SwiftSyntaxMacros

extension VariableDeclSyntax {
    var first: PatternBindingSyntax? { bindings.first }
    var isComputed: Bool { first?.isComputed == true }
    /// A stored variable that is no optional and has no value
    var needsValue: Bool {
        guard let first, first.initializer == nil, !isComputed else { return false }
        return first.typeAnnotation.map { !$0.type.storable.is(OptionalTypeSyntax.self) } ?? true
    }
}

extension PersistentModelMacro {
    static func check(_ node: AttributeSyntax, _ declaration: some DeclGroupSyntax, name: String, isSubclass: Bool, in context: some MacroExpansionContext) {
        let kinds: [(SyntaxKind, String)] = [(.structDecl, "struct"), (.enumDecl, "enumeration"), (.actorDecl, "actor")]
        if let (_, kind) = kinds.first(where: { $0.0 == declaration.kind }) {
            context.say(node, "'@Model' cannot be applied to \(kind) type '\(name)'")
        }
        if let generics = declaration.as(ClassDeclSyntax.self)?.genericParameterClause {
            context.say(node, "'@Model' cannot be applied to a class '\(name)' with a generic clause '\(generics.trimmed)'")
        }
        let members = declaration.memberBlock.members
        if !members.contains(where: { $0.decl.is(InitializerDeclSyntax.self) }) {
            context.say(declaration, "@Model requires an initializer be provided for '\(name)'")
        }
        if isSubclass { checkAvailability(declaration, in: context) }
        let variables = members.compactMap { $0.decl.as(VariableDeclSyntax.self) }
        for variable in variables { check(variable, in: context) }
        for kind in ["Unique", "Index"] {
            let macros = members.compactMap { $0.decl.as(MacroExpansionDeclSyntax.self) }.filter { $0.macroName.text == kind }
            if macros.count > 1 { context.say(macros[1], "#\(kind) can only be used once per PersistentModel") }
            for macro in macros.prefix(1) { checkKeyPaths(of: macro, model: name, variables, in: context) }
        }
    }

    /// A model that inherits from another one needs the systems of 2025, and has to say so.
    private static func checkAvailability(_ declaration: some DeclGroupSyntax, in context: some MacroExpansionContext) {
        let versions = declaration.attributes.flatMap { attribute -> [PlatformVersionSyntax] in
            guard case .availability(let list)? = attribute.as(AttributeSyntax.self)?.arguments else { return [] }
            return list.compactMap {
                guard case .availabilityVersionRestriction(let it) = $0.argument else { return nil }
                return ["iOS", "macOS", "tvOS", "watchOS", "visionOS"].contains(it.platform.text) ? it : nil
            }
        }
        if versions.isEmpty {
            context.say(declaration, "A PersistentModel Subclass is required to have platform availability specified")
        }
        for it in versions where Int(it.version?.major.text ?? "") ?? 0 < 26 {
            context.say(declaration, "A PersistentModel Subclass requires \(it.platform.text) 26.0 or greater")
        }
    }

    private static func check(_ variable: VariableDeclSyntax, in context: some MacroExpansionContext) {
        guard let binding = variable.first, let name = binding.identifier?.identifierText else { return }
        let attributes = ["Attribute", "Relationship"].compactMap { variable.attributes.attribute(named: $0) }
        if variable.isComputed {
            for one in attributes {
                context.say(one, "@\(one.simpleName) has no effect on computed property '\(name)'", .warning)
            }
            return
        }
        if variable.isStatic { return }
        if variable.attributes.has("Transient") {
            if variable.needsValue { context.say(variable, "@Transient requires non-optional property '\(name)' to have a default value") }
            return
        }
        if name == "description" { context.say(binding, "A stored property cannot be named '\(name)'") }
        if binding.initializer?.value.firstToken(viewMode: .sourceAccurate)?.tokenKind == .period {
            context.say(binding, "A default value requires a fully qualified domain named value")
        }
        guard let attribute = attributes.first, attribute.simpleName == "Attribute" else { return }
        if attributes.count > 1 { context.say(attribute, "@Attribute and @Relationship cannot be composed") }
        if variable.needsValue, attribute.arguments?.description.contains(".ephemeral") == true {
            context.say(variable, "@Attribute(.ephemeral) requires non-optional property '\(name)' to have a default value; this will be an error in a future version", .warning)
        }
    }

    private static func checkKeyPaths(of macro: MacroExpansionDeclSyntax, model: String, _ variables: [VariableDeclSyntax], in context: some MacroExpansionContext) {
        let kind = macro.macroName.text
        let (one, use) = kind == "Unique" ? ("constraint", "an Unique Constraint") : ("index", "an Index")
        if let type = macro.genericArgumentClause?.arguments.first, type.trimmedDescription != model {
            context.say(type, "#\(kind) is constrained to another PersistentModel - '\(type.trimmed)' expected - '\(model)'")
        }
        var seen: Set<String> = []
        for argument in macro.arguments {
            // `[\.a]`, or `.binary([\.a])` in an index
            let call = argument.expression.as(FunctionCallExprSyntax.self)
            let list = call?.arguments.first?.expression ?? argument.expression
            guard let paths = list.as(ArrayExprSyntax.self) else {
                if call == nil { context.say(list, "#\(kind) expects an Array Expression with Keypaths - \(list.trimmed)") }
                continue
            }
            if !seen.insert(paths.trimmedDescription).inserted { context.say(paths, "#\(kind) has a duplicate \(one) - \(paths.trimmed)") }
            for path in paths.elements.compactMap({ $0.expression.as(KeyPathExprSyntax.self) }) {
                for property in path.components.compactMap({ $0.component.as(KeyPathPropertyComponentSyntax.self) }) {
                    let name = property.declName.baseName.identifierText
                    let variable = variables.first { $0.first?.identifier?.identifierText == name }
                    if let variable, ModelAnalysis.isPersisted(variable) { continue }
                    let state = variable.map { $0.isComputed ? "computed" : $0.isStatic ? "non-stored" : "transient" } ?? "non-stored"
                    context.say(property, "A \(state) property - \(name) - cannot be used in \(use)")
                }
            }
        }
    }
}

/// @Attribute and @Relationship at a place where @Model does not read them
func checkUse(of node: AttributeSyntax, on declaration: some DeclSyntaxProtocol, in context: some MacroExpansionContext) {
    if let outer = context.lexicalContext.first, !outer.is(ClassDeclSyntax.self) {
        context.say(node, "@\(node.simpleName) can only be used within a class", .warning)
    }
    guard let variable = declaration.as(VariableDeclSyntax.self) else {
        return context.say(node, "@\(node.simpleName) can only be used with a persistable property", .warning)
    }
    if variable.isStatic || variable.isComputed {
        context.say(node, "@\(node.simpleName) can only be used with a stored property", .warning)
    }
}

/// #Unique and #Index outside of a class
func checkPlace(of node: some FreestandingMacroExpansionSyntax, in context: some MacroExpansionContext) {
    if context.lexicalContext.first?.is(ClassDeclSyntax.self) != true {
        context.say(node, "#\(node.macroName.text) can only be used within a class")
    }
}
