import SwiftUI

// What save_try.py uses by hand and saves: names that two things have, a field, a password, a question, and something that comes late.
final class Model: ObservableObject {
  @Published var asks = false
  @Published var said = "nothing yet"
  @Published var late = false
  @Published var name = ""
  @Published var pass = ""
}

@main struct SaveTry: App {
  @StateObject private var m = Model()
  var body: some Scene {
    WindowGroup {
      VStack(spacing: 14) {
        Text(m.said).accessibilityIdentifier("said")
        Button("Ask") { m.asks = true }.accessibilityIdentifier("ask")
        Button("Load") { DispatchQueue.main.asyncAfter(deadline: .now() + 2) { m.late = true } }
        HStack { Button("Remove") { m.said = "first" }; Button("Remove") { m.said = "second" } }
        TextField("Name", text: $m.name).accessibilityIdentifier("name").textFieldStyle(.roundedBorder)
        SecureField("Password", text: $m.pass).textFieldStyle(.roundedBorder)
        Text("\(m.pass.count) characters for \(m.name)")
        if m.late { Text("Costs $5 (today)") }
      }.padding()
      .alert("Delete the cart?", isPresented: $m.asks) {
        Button("Delete", role: .destructive) { m.said = "deleted" }
        Button("Cancel", role: .cancel) { m.said = "kept" }
      }
    }
  }
}
