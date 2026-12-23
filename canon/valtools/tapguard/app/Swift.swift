// The same rows in SwiftUI.
import SwiftUI

@MainActor final class Model: ObservableObject, Stage {
    static weak var last: Model?
    let row: Row
    @Published var path: [Int] = []
    @Published var sheet = false
    @Published var alert = false
    @Published var moved = false
    @Published var gone = false
    @Published var label: String
    @Published var big = false
    @Published var count = 0
    @Published var touched = false
    @Published var asked = 0
    @Published var text = "hello world again"
    @Published var rows = (1...8).map { "Item \($0)" }
    init(_ row: Row) { self.row = row; label = row.name.hasPrefix("buy") ? "Buy" : "Open"; Model.last = self }

    @Published var said: String?
    func say(_ what: String) { said = what }
    func open(_ how: String) {
        switch how {
        case "sheet": sheet = true
        case "alert": alert = true
        default: path.append(1)
        }
    }
    func change(_ what: String) {
        switch what {
        case "moves": withAnimation(.easeInOut(duration: 0.25)) { moved = true }
        case "gone": gone = true
        case "label": label = "Bought"
        case "task": asked += 1
        case "shifts": withAnimation { rows.insert("New item", at: 0) }
        default: break
        }
    }
    func animate(_ seconds: Double, then: @escaping @MainActor () -> Void) {
        withAnimation(.linear(duration: seconds)) { big = true } completion: { then() }
    }
}

struct Screen: View {
    @StateObject var model: Model
    init(model: Model) { _model = StateObject(wrappedValue: model) }
    var row: Row { model.row }

    var body: some View {
        NavigationStack(path: $model.path) {
            content
                .navigationTitle("Old").navigationBarTitleDisplayMode(.inline)
                .navigationDestination(for: Int.self) { _ in New(row: row).navigationTitle("New") }
        }
        .task(id: model.asked) {
            guard let (ms, go) = Late.view, model.asked > 0 else { return }
            try? await Task.sleep(nanoseconds: UInt64(ms * 1e6)); go()
        }
        .sheet(isPresented: $model.sheet) { New(row: row) }
        .alert("New", isPresented: $model.alert) { Button("Delete", role: .destructive) { row.log("press", "Delete") } } message: { Text("It came late") }
        .onChange(of: model.alert) { _, on in if on { DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) { row.pending = false; row.log("shown") } } }
    }

    func key(_ label: String, _ act: @escaping () -> Void) -> some View {
        Button(action: act) { Text(label).frame(maxWidth: .infinity, maxHeight: .infinity) }.buttonStyle(.borderedProminent)
    }
    @ViewBuilder var content: some View {
        ZStack(alignment: .topLeading) {
            Color.clear
            Text(verbatim: model.touched ? "Total \(model.count)" : model.said ?? "Ready \(row.id)").offset(x: 40, y: 60)
            switch row.name.split(separator: "-").first.map(String.init) ?? "" {
            case "count":
                ForEach([0, 1], id: \.self) { i in
                    let label = i == 0 ? "Add" : "Take"
                    key(label) { row.log("press", label); model.touched = true; model.count += i == 0 ? 1 : -1 }
                        .frame(width: 150, height: 56).offset(x: 41 + 170 * CGFloat(i), y: 370)
                }
            case "keypad":
                ZStack(alignment: .topLeading) {
                    ForEach(0..<4, id: \.self) { i in
                        key("\(i + 1)") { row.log("press", "\(i + 1)"); row.presses += 1; model.say("Pressed \(row.presses)") }.frame(width: 60, height: 60).offset(x: CGFloat(i % 2) * 68, y: CGFloat(i / 2) * 68)
                    }
                }
                .frame(width: 128, height: 128, alignment: .topLeading).contentShape(Rectangle())
                .simultaneousGesture(TapGesture(count: 2).onEnded { row.log("double") }).offset(x: 101, y: 370)
            case "double":
                Color.teal.frame(width: 200, height: 56).contentShape(Rectangle())
                    .onTapGesture(count: 2) { row.log("double") }.onTapGesture { row.log("single") }
                    .accessibilityElement().accessibilityLabel("Photo").accessibilityAddTraits(.isButton).offset(x: 101, y: 370)
            case "text":
                TextField("Name", text: $model.text).textFieldStyle(.roundedBorder).accessibilityLabel("Name").frame(width: 320).offset(x: 41, y: 160)
            case "list":
                List(model.rows, id: \.self) { item in Button(item) { pressed(model, item) } }.frame(width: 402, height: 500).offset(y: 120)
            case "behind":
                key("Open") { row.log("press", "Open") }.frame(width: 200, height: 56).offset(x: 101, y: 370)
                key("Show") { model.say("Pressed 1"); row.log("show"); row.pending = true; row.opened = true; model.open("page"); row.log("open") }
                    .frame(width: 200, height: 56).offset(x: 101, y: 460)
            default:
                if model.moved { key("Sell") { row.log("press", "Sell") }.frame(width: 200, height: 56).offset(x: 101, y: 370) }
                if !model.gone {
                    key(model.label) { pressed(model, model.label) }.frame(width: 200, height: 56).scaleEffect(model.big ? 1.08 : 1)
                        .offset(x: 101, y: model.moved ? 500 : 370)
                }
            }
        }
    }
}

/// The page that comes in: all of it is one button.
struct New: View {
    let row: Row
    var body: some View {
        Button { row.log("press", "Delete") } label: { Text("Delete").frame(maxWidth: .infinity, maxHeight: .infinity).background(Color.yellow) }
            .onAppear { DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) { row.pending = false; row.log("shown") } }
    }
}
