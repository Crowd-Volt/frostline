// Goes along with every patch: the views are drawn again with the new code, and keep their state.
//
// SwiftUI's views live in one graph of values, each computed again only when something it read has changed. New code is no such change, so all
// values are marked as out of date: every `body` runs again, and what the graph keeps (@State and the like) stays.
// The graph is not public. A view of our own is asked for it while SwiftUI updates that view. Three functions of Apple's AttributeGraph are
// used, all looked up by name. When one is missing, or the graph is not found, flb_live_redraw answers why, and flb builds and starts the app
// again instead: a picture without a redraw would be the old one.
import Darwin
import SwiftUI
import UIKit

nonisolated(unsafe) private let library = dlopen("/System/Library/PrivateFrameworks/AttributeGraph.framework/AttributeGraph", RTLD_NOW)
private func symbol<T>(_ name: String, _: T.Type) -> T? { dlsym(library, name).map { unsafeBitCast($0, to: T.self) } }
private typealias Current = @convention(c) () -> UInt32
private typealias GraphOf = @convention(c) (UInt32) -> UnsafeMutableRawPointer?
private typealias Invalidate = @convention(c) (UnsafeMutableRawPointer) -> Void

nonisolated(unsafe) private var graph: UnsafeMutableRawPointer?
nonisolated(unsafe) private var probe: UIViewController?  // kept: the pointer is good only while the probe's own part of the graph lives

private struct Asker: DynamicProperty {
    nonisolated init() {}
    mutating func update() {
        guard graph == nil, let value = symbol("AGGraphGetCurrentAttribute", Current.self)?(), value > 2 else { return }
        graph = symbol("AGGraphGetAttributeGraph", GraphOf.self)?(value)
    }
}
private struct Probe: View {
    var asker = Asker()
    var body: some View { Color.clear }
}

@MainActor private func again() -> String? {
    for name in ["AGGraphGetCurrentAttribute", "AGGraphGetAttributeGraph", "AGGraphInvalidateAllValues"] where dlsym(library, name) == nil {
        return "this iOS has no \(name), with which SwiftUI draws again"
    }
    let windows = UIApplication.shared.connectedScenes.compactMap { ($0 as? UIWindowScene)?.windows }.flatMap { $0 }
    func hosts(_ view: UIView) -> [UIView] { (String(describing: type(of: view)).contains("HostingView") ? [view] : []) + view.subviews.flatMap(hosts) }
    let found = windows.flatMap(hosts)
    if found.isEmpty { return "no SwiftUI view is on the screen, and UIKit has no way to draw everything again" }
    let c = UIHostingController(rootView: Probe())
    probe = c
    c.view.frame = CGRect(x: 0, y: 0, width: 1, height: 1)
    c._render(seconds: 0)
    if graph == nil, let window = windows.first {
        window.addSubview(c.view)
        c.view.layoutIfNeeded()
        c.view.removeFromSuperview()
    }
    guard let graph, let invalidate = symbol("AGGraphInvalidateAllValues", Invalidate.self) else { return "SwiftUI's graph was not found" }
    invalidate(graph)
    found.forEach { $0.setNeedsLayout() }
    windows.forEach { $0.layoutIfNeeded() }
    return nil
}

nonisolated(unsafe) private var why: UnsafeMutablePointer<CChar>?
/// nil, or why nothing was drawn again.
@_cdecl("flb_live_redraw") public func redraw() -> UnsafePointer<CChar>? {
    MainActor.assumeIsolated { why = again().flatMap { strdup($0) } }
    return why.map { UnsafePointer($0) }
}
