// @UnionValue enum Item { case text(String), number(Int) }: a parameter of an intent that takes any one of some types. The enum becomes an
// `_IntentValueRepresentable` with one resolver for each type and, in an SDK that has it, an `AppUnionValue` with an enum of the cases' names.
//
// How a resolver is called after its type, and which systems the second extension names, is after crates/paron/src/swift/macros/AppIntentsMacros.swift
// of Paron, commit defc047, Copyright (c) 2026 Matin Zadeh Dolatabad, MIT (buildkit/NOTICE).
import FLMacroSupport
import SwiftSyntax
import SwiftSyntaxBuilder
import SwiftSyntaxMacros

public struct _UnionValueMacro: ExtensionMacro {
    public static func expansion(of node: AttributeSyntax, attachedTo declaration: some DeclGroupSyntax,
                                 providingExtensionsOf type: some TypeSyntaxProtocol, conformingTo protocols: [TypeSyntax],
                                 in context: some MacroExpansionContext) throws -> [ExtensionDeclSyntax] {
        guard let union = declaration.as(EnumDeclSyntax.self) else { throw FLMacroError("@UnionValue can only be applied to enums") }
        let cases = try union.memberBlock.members.compactMap { $0.decl.as(EnumCaseDeclSyntax.self) }.flatMap(\.elements).map(Case.init)
        guard !cases.isEmpty else { throw FLMacroError("@UnionValue requires at least one enum case") }
        guard Set(cases.map(\.type)).count == cases.count else {
            throw FLMacroError("@UnionValue requires that the associated values all have distinct types")
        }

        let name = type.trimmedDescription
        let level = union.modifiers.accessLevel.flatMap { [.open, .public, .package, .internal].contains($0) ? "\($0) " : nil } ?? ""
        let available = union.attributes.compactMap { $0.as(AttributeSyntax.self) }.filter { $0.simpleName == "available" }
        func lines(_ line: (Case) -> String) -> String { cases.map(line).joined(separator: "\n") }

        let value: DeclSyntax = """
            \(raw: available.map { $0.trimmedDescription + "\n" }.joined())nonisolated extension \(raw: name): _IntentValueRepresentable {
                \(raw: level)static var allIntentValueTypes: [any _IntentValue.Type] {
                    [\(raw: cases.map { "\($0.type).self" }.joined(separator: ", "))]
                }
                \(raw: level)var asIntentValue: any _IntentValue {
                    switch self {
                    \(raw: lines { "case let .\($0.name)(\($0.label)_1):\n    return _1" })
                    }
                }
                @ResolverSpecificationBuilder<Self> \(raw: level)static var defaultResolverSpecification: some ResolverSpecification {
                    \(raw: lines { "\($0.resolver)()" })
                }
                \(raw: lines { """
                    struct \($0.resolver): AppIntents.Resolver {
                        func resolve(from input: \($0.type), context: IntentParameterContext<\(name)>) async throws -> \(name)? {
                            .\($0.name)(\($0.label)input)
                        }
                    }
                    """ })
            }
            """
        // The compiler names the protocols that the SDK's declaration of the macro asks for. iOS 26 has no `AppUnionValue`.
        guard protocols.contains(where: { $0.trimmedDescription.hasSuffix("AppUnionValue") }) else { return [value.cast(ExtensionDeclSyntax.self)] }
        let names = union.name.text.filter { $0 != "`" } + "Cases"
        let provider: DeclSyntax = """
            \(raw: systems(with: available).joined(separator: " ")) nonisolated extension \(raw: name): AppUnionValue {
                \(raw: level)typealias Cases = \(raw: names)
                \(raw: level)enum \(raw: names): String, AppUnionValueCasesProviding {
                    \(raw: level == "internal " ? "" : level)typealias UnionValue = \(raw: name)
                    \(raw: lines { "case `\($0.name.filter { $0 != "`" })`" })
                }
            }
            """
        return [value.cast(ExtensionDeclSyntax.self), provider.cast(ExtensionDeclSyntax.self)]
    }

    /// The `@available` of the second extension: version 27 of each system, or the later one that the enum needs, without the systems that the enum is not for.
    private static func systems(with attributes: [AttributeSyntax]) -> [String] {
        var all: [String] = [], without: Set<String> = [], versions: [String: (Int, Int)] = [:]
        for attribute in attributes {
            guard case .availability(let parts)? = attribute.arguments else { continue }
            let words = parts.map { $0.argument.trimmedDescription }
            if words.first == "*" { all.append(attribute.trimmedDescription) }
            if words.count > 1, words[1] == "unavailable" { without.insert(words[0]) }
            for part in parts {
                guard case .availabilityVersionRestriction(let system) = part.argument, let version = system.version, let major = Int(version.major.text) else { continue }
                let needed = (major, version.components.first.flatMap { Int($0.number.text) } ?? 0), known = versions[system.platform.text] ?? (27, 0)
                versions[system.platform.text] = known < needed ? needed : known
            }
        }
        let with = ["macOS", "iOS", "watchOS", "tvOS", "visionOS"].filter { !without.contains($0) }.map { system in
            let (major, minor) = versions[system] ?? (27, 0)
            return "@available(\(system) \(major).\(minor), *)"
        }
        return all + with + without.sorted().map { "@available(\($0), unavailable)" }
    }
}

/// A case, which has one value.
private struct Case {
    let name: String
    /// `value: ` for `case text(value: String)`, else nothing.
    let label: String
    let type: String
    let resolver: String

    init(_ element: EnumCaseElementSyntax) throws {
        guard let values = element.parameterClause?.parameters, values.count == 1, let value = values.first else {
            throw FLMacroError("@UnionValue requires that each enum case have exactly one associated value")
        }
        name = element.name.text
        label = value.firstName.map { "\($0.text): " } ?? ""
        type = value.type.trimmedDescription
        let word = Case.word(for: value.type)
        resolver = word.prefix(1).uppercased() + word.dropFirst() + "Resolver"
    }

    /// A type as a part of a name: `[Int]?` is `IntArrayOptional`, `Foundation.URL` is `Foundation_URL`.
    private static func word(for type: TypeSyntax) -> String {
        if let array = type.as(ArrayTypeSyntax.self) { return word(for: array.element) + "Array" }
        if let optional = type.as(OptionalTypeSyntax.self) { return word(for: optional.wrappedType) + "Optional" }
        if let member = type.as(MemberTypeSyntax.self) {
            return ([word(for: member.baseType), member.name.text.filter { $0 != "`" }] + words(for: member.genericArgumentClause)).joined(separator: "_")
        }
        if let plain = type.as(IdentifierTypeSyntax.self) {
            let inner = words(for: plain.genericArgumentClause)
            if inner.count == 1, ["Array", "Optional", "Set"].contains(plain.name.text) { return inner[0] + plain.name.text }
            return ([plain.name.text.filter { $0 != "`" }] + inner).joined(separator: "_")
        }
        // No type of an intent's parameter; the compiler says so at the case.
        return String(type.trimmedDescription.map { $0.isLetter || $0.isNumber ? $0 : "_" })
    }

    private static func words(for clause: GenericArgumentClauseSyntax?) -> [String] {
        (clause?.arguments ?? []).map { one in one.argument.as(TypeSyntax.self).map(word) ?? one.argument.trimmedDescription }
    }
}
