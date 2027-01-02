import Contacts
import SwiftUI

/// One tab for the controls, one for the gestures, one for a long list.
struct Screens: View {
    var body: some View {
        TabView {
            Controls().tabItem { Label("Controls", systemImage: "switch.2") }
            Gestures().tabItem { Label("Gestures", systemImage: "hand.draw") }
            Rows().tabItem { Label("Rows", systemImage: "list.bullet") }
        }
    }
}

/// Each control with a line that says what it holds.
struct Controls: View {
    @State private var taps = 0
    @State private var on = false
    @State private var volume = 0.2
    @State private var count = 1
    @State private var name = ""
    @State private var secret = ""
    @State private var colour = "Red"
    @State private var size = "S"
    @State private var asks = false
    @State private var choice = "none"
    @State private var sheet = false
    @State private var chooses = false
    @State private var late = false
    @State private var link = "none"
    @State private var access = "unknown"
    @Environment(\.scenePhase) private var phase
    @Environment(\.colorScheme) private var scheme
    @State private var phases: [String] = []

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 10) {
                Text("taps \(taps)").accessibilityIdentifier("taps")
                HStack {
                    Button("Tap") { taps += 1 }.accessibilityIdentifier("tap")
                    Button("Not now") {}.disabled(true)
                    Button("Later") { DispatchQueue.main.asyncAfter(deadline: .now() + 2) { late.toggle() } }
                    if late { Text("Here now") }
                }
                Toggle("Switch", isOn: $on)
                Slider(value: $volume).accessibilityLabel("Volume")
                Text("volume \(Int((volume * 100).rounded()))").accessibilityIdentifier("volume")
                Stepper("Count \(count)", value: $count)
                TextField("Name", text: $name).accessibilityIdentifier("name")
                SecureField("Secret", text: $secret)
                Text("name [\(name)], secret \(secret.count)").accessibilityIdentifier("typed")
                Picker("Size", selection: $size) { ForEach(["S", "M", "L"], id: \.self) { Text($0) } }.pickerStyle(.segmented)
                Picker("Colour", selection: $colour) { ForEach(["Red", "Green", "Blue", "White"], id: \.self) { Text($0) } }.pickerStyle(.wheel).frame(height: 90)
                Text("size \(size), colour \(colour)").accessibilityIdentifier("picked")
                HStack {
                    Button("Ask") { asks = true }
                    Button("Choose") { chooses = true }
                    Button("Sheet") { sheet = true }
                    Menu("More") { Button("Rename") { choice = "rename" } }
                }
                HStack {
                    Button("Contacts") { CNContactStore().requestAccess(for: .contacts) { ok, _ in Task { @MainActor in access = ok ? "allowed" : "denied" } } }
                    Button("Crash") { fatalError("as asked") }
                    Button("Quit") { exit(0) }
                }
                Text("choice \(choice), contacts \(access)").accessibilityIdentifier("choice")
                Text("link \(link)").accessibilityIdentifier("link")
                Text("arguments \(ProcessInfo.processInfo.arguments.dropFirst().joined(separator: " ")), word \(ProcessInfo.processInfo.environment["WORD"] ?? "none")").accessibilityIdentifier("given")
                Text("looks \(scheme == .dark ? "dark" : "light"), phases \(phases.joined(separator: " "))").accessibilityIdentifier("phases")
            }.padding().buttonStyle(.bordered)
        }
        .alert("Delete it?", isPresented: $asks) {
            Button("Delete", role: .destructive) { choice = "delete" }
            Button("Keep", role: .cancel) { choice = "keep" }
        }
        .confirmationDialog("Which?", isPresented: $chooses, titleVisibility: .visible) { Button("First") { choice = "first" } }
        .sheet(isPresented: $sheet) { Text("On the sheet"); Button("Close") { sheet = false } }
        .onOpenURL { link = $0.absoluteString }
        .onChange(of: phase) { _, new in phases.append("\(new)") }
    }
}

struct Gestures: View {
    @State private var said = "none"
    @State private var scale = 1.0
    @State private var angle = 0.0
    @State private var pairs = 0
    var body: some View {
        VStack(spacing: 14) {
            Text("said \(said)").accessibilityIdentifier("said")
            Text("scale \(String(format: "%.1f", scale)), angle \(Int(angle))").accessibilityIdentifier("turned")
            // the text itself has to lie under both fingers: XCTest taps nothing when a part of the element, or what covers it, is found there
            Text("pairs \(pairs)").frame(maxWidth: .infinity, minHeight: 44).contentShape(Rectangle()).gesture(TwoFingers { pairs += 1 }).accessibilityIdentifier("pairs")
            pad("Double").onTapGesture(count: 2) { said = "double" }
            pad("Long").onLongPressGesture(minimumDuration: 1) { said = "long" }
            pad("Drag").gesture(DragGesture().onEnded { said = abs($0.translation.width) > abs($0.translation.height) ? ($0.translation.width > 0 ? "right" : "left") : ($0.translation.height > 0 ? "down" : "up") })
            pad("Pinch").frame(height: 170).gesture(MagnifyGesture().onChanged { scale = $0.magnification }.simultaneously(with: RotateGesture().onChanged { angle = $0.rotation.degrees }))
            GeometryReader { _ in pad("Point").onTapGesture(coordinateSpace: .local) { at in said = "at \(Int(at.x / 10)) \(Int(at.y / 10))" } }
        }.padding()
    }
    private func pad(_ name: String) -> some View {
        Text(name).frame(maxWidth: .infinity, maxHeight: .infinity).background(Color.blue.opacity(0.2)).contentShape(Rectangle()).accessibilityElement().accessibilityLabel(name).accessibilityAddTraits(.isButton)
    }
}

/// Each tap of two fingers at once: a tap of one finger does not count.
struct TwoFingers: UIGestureRecognizerRepresentable {
    let seen: () -> Void
    func makeUIGestureRecognizer(context: Context) -> UITapGestureRecognizer { let it = UITapGestureRecognizer(); it.numberOfTouchesRequired = 2; return it }
    func handleUIGestureRecognizerAction(_ recognizer: UITapGestureRecognizer, context: Context) { seen() }
}

struct Rows: View {
    @State private var rows = (1...60).map { "Row \($0)" }
    @State private var words = ""
    @State private var fresh = 0
    var body: some View {
        NavigationStack {
            List {
                Text("fresh \(fresh)").accessibilityIdentifier("fresh")
                ForEach(rows.filter { words.isEmpty || $0.contains(words) }, id: \.self) { row in NavigationLink(row) { Text("About \(row)").navigationTitle(row) } }
                    .onDelete { rows.remove(atOffsets: $0) }
            }
            .refreshable { fresh += 1 }
            .searchable(text: $words)
            .navigationTitle("All rows")
        }
    }
}
