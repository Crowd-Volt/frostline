// livediff: may this edit go into the running app, and if so, what is the patch?
//
//   livediff --module M [--touched ID,ID...] [--types A,B...] BASE.swift NEW.swift
//
// BASE is the file as the running app was built from it, NEW is the file now. The two are parsed with Swift's own parser and
// walked side by side. The answer (one JSON line) is `same`, `replace` with the text of a patch file, or `relaunch` with the
// reason. It is `replace` only when every token outside the bodies of replaceable functions and computed properties is the
// same: an edit is allowed because it is recognised, never because nothing suspicious was seen.
// Functions, computed properties, constants, types and imports may also come and go, when no unchanged line can notice (`Added` below). What the caller has to
// look for in the other files (`Type.name` for a member of a struct or enum: other code reaches it by `.name` or where it names the type):
//   came       no other file may name it as the app was built. One that names it now is compiled together with this one: it means what is in this patch
//   went       no other file may name it now
//   elsewhere  no other file may name it, then or now
// Those of them in `shared` can be named from another module too, those in `statics` belong to a type itself (`.name` may mean one). A file whose BASE is empty is a new one: all of it came. It is `same` where nothing calls it,
// and has a `patch` all the same, for the files that do.
// `--requirements FILE` holds the names a protocol may ask for (made by --list-requirements and --list-objc).
// The patch notes which of the changed parts ran (`Marks` below): `parts` names them. One that has not run since the patch came is not
// in the picture, and whoever shows the picture must say so. --plain leaves the notes out.
// Members of --touched were replaced in this process before: they are in every later patch, also when they are back at BASE.
// A page (a struct that is a View or a ViewModifier) whose stored properties, function signatures or the like changed gets a stand-in (`StandIn` below).
import Foundation
import SwiftParser
import SwiftSyntax

var args = Array(CommandLine.arguments.dropFirst())
func option(_ name: String) -> String? {
    guard let i = args.firstIndex(of: name), i + 1 < args.count else { return nil }
    let v = args[i + 1]
    args.removeSubrange(i...(i + 1))
    return v
}
func answer(_ d: [String: Any]) -> Never {
    print(String(decoding: try! JSONSerialization.data(withJSONObject: d, options: [.sortedKeys, .withoutEscapingSlashes]), as: UTF8.self))
    exit(0)
}
let plain = args.firstIndex(of: "--plain").map { args.remove(at: $0) } != nil, firstMark = Int(option("--marks-from") ?? "0") ?? 0
let module = option("--module") ?? "App", touched = Set((option("--touched") ?? "").split(separator: ",").map(String.init))
let types = (option("--types") ?? "").split(separator: ",").map(String.init)
if args.first == "--list-types" {  // the top-level types of files, for the aliases below
    var names: [String] = []
    for f in args.dropFirst() {
        for s in Parser.parse(source: (try? String(contentsOfFile: f, encoding: .utf8)) ?? "").statements {
            if let d = s.item.asProtocol(NamedDeclSyntax.self), let g = s.item.asProtocol(DeclGroupSyntax.self), !s.item.is(ProtocolDeclSyntax.self),
                !g.attributes.description.contains("@available")
            {
                names.append(d.name.text)
            }
        }
    }
    print(names.joined(separator: ","))
    exit(0)
}
if args.first == "--list-requirements" {
    let l = Asked(viewMode: .sourceAccurate)
    for f in args.dropFirst() { l.walk(Parser.parse(source: (try? String(contentsOfFile: f, encoding: .utf8)) ?? "")) }
    print(l.names.sorted().joined(separator: "\n"))
    exit(0)
}
if let f = option("--requirements"), let t = try? String(contentsOfFile: f, encoding: .utf8) {  // a line `objc NAME` or `NAME`
    for l in t.split(separator: "\n") { if l.hasPrefix("objc ") { Added.askedObjC.append(String(l.dropFirst(5))) } else { Added.asked.insert(String(l)) } }
}
guard args.count == 2, let baseText = try? String(contentsOfFile: args[0], encoding: .utf8), let newText = try? String(contentsOfFile: args[1], encoding: .utf8) else {
    fputs("usage: see the top of main.swift\n", stderr)
    exit(2)
}
let base = Parser.parse(source: baseText), now = Parser.parse(source: newText)
if now.hasError { answer(["verdict": "relaunch", "reason": "the file does not parse; the build will say where"]) }
if base.hasError { answer(["verdict": "relaunch", "reason": "the file the app was built from does not parse"]) }
/// An import may come and go: it is part of the patch, and what the app has not loaded the patch does not find, so it does not load either. Not one that hands its module on.
func imports(_ s: Syntax) -> Bool {
    if let i = s.as(ImportDeclSyntax.self) {
        return i.attributes.allSatisfy { ["preconcurrency", "testable"].contains($0.as(AttributeSyntax.self)?.attributeName.trimmedDescription) }
    }
    guard let c = s.as(IfConfigDeclSyntax.self) else { return false }
    return c.clauses.allSatisfy { $0.elements == nil || $0.elements?.as(CodeBlockItemListSyntax.self)?.allSatisfy { imports(Syntax($0.item)) } == true }
}
/// What the app on screen was built from: without `#Preview`, which expands to nothing in our builds. A change in one, or a new one, changes no app.
func inApp(_ f: SourceFileSyntax) -> [Syntax] {
    f.statements.map { Syntax($0.item) }.filter {
        $0.as(MacroExpansionDeclSyntax.self)?.macroName.text != "Preview" && $0.as(MacroExpansionExprSyntax.self)?.macroName.text != "Preview" && !imports($0)
    }
}
var differ: Differ, standIns: [String: String] = [:]
repeat {
    differ = Differ(file: args[1], module: module, touched: touched, old: base, new: now)
    differ.marks = !plain
    differ.firstMark = firstMark
    differ.standIns = standIns
    do {
        try differ.items(inApp(base), inApp(now), [], replaceable: nil, scope: .file)
        break
    } catch is Again { standIns = differ.standIns } catch let r as Relaunch { answer(["verdict": "relaunch", "reason": r.reason]) }
} while true
/// What the caller has to look for in the other files.
func told(_ more: [String: Any]) -> [String: Any] {
    guard !differ.news.isEmpty || !differ.members.isEmpty else { return more }
    return more.merging([
        "added": differ.news, "came": differ.came.sorted(), "went": differ.went.sorted(), "elsewhere": differ.elsewhere.sorted(), "shared": differ.shared.sorted(),
        "statics": differ.statics.sorted(), "new": differ.newCode,
    ]) { x, _ in x }
}
if differ.members.isEmpty && differ.fresh.isEmpty { answer(told(["verdict": "same"])) }
let all = differ.fresh + differ.members
let notes =
    plain
    ? ""
    : """
    @_silgen_name("flb_live_mark") nonisolated private func flbLiveMark(_ number: UInt32)
    @inline(never) nonisolated private func flbMark(_ number: UInt32) { flbLiveMark(number) }
    @discardableResult @inline(never) nonisolated private func flbMark<T>(_ number: UInt32, _ value: T) -> T { flbLiveMark(number); return value }

    """
var patch = "@_private(sourceFile: \"\((args[1] as NSString).lastPathComponent)\") import \(module)\n"
patch += now.statements.filter { $0.item.is(ImportDeclSyntax.self) || imports(Syntax($0.item)) }.map { closed(differ.place($0) + $0.trimmedDescription) + "\n" }.joined()
// In the app's own files its types come before those of the frameworks; here both are imported and would be ambiguous.
let used = Set(all.flatMap { Parser.parse(source: $0.code).tokens(viewMode: .sourceAccurate).map(\.text) + $0.context })
patch += types.filter(used.contains).map { "fileprivate typealias \($0) = \(module).\($0)" }.joined(separator: "\n") + "\n"
for m in all {
    patch += closed(m.context.isEmpty ? m.code : "extension \(m.context.joined(separator: ".")) {\n\(m.code)\n}") + "\n"
}
patch += notes
if differ.members.isEmpty { answer(told(["verdict": "same", "patch": patch])) }  // what came is used by nobody in this file: there is nothing to show
answer(
    told([
        "verdict": "replace", "parts": differ.parts, "patch": patch, "members": differ.members.map(\.id), "changed": differ.changed, "kinds": differ.members.map(\.kind),
        "standIns": standIns.keys.sorted(), "anew": differ.anew,
    ]))
