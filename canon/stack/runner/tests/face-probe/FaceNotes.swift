// FaceNotes: the same question from SwiftUI, as an app with locked notes asks it. build.sh builds it when SWIFTC is set. Our own code.
import LocalAuthentication
import SwiftUI

@main
struct FaceNotes: App {
  var body: some Scene { WindowGroup { Notes() } }
}

struct Notes: View {
  @State private var open = false
  @State private var said = "Your notes are locked"

  var body: some View {
    NavigationStack {
      if open {
        List(["Milk and bread", "Call Ana on Monday"], id: \.self) { Text($0) }.navigationTitle("Notes")
      } else {
        VStack(spacing: 24) {
          Image(systemName: "lock.fill").font(.largeTitle)
          Text(said)
          Button("Unlock notes") { Task { await unlock() } }.buttonStyle(.borderedProminent)
        }
      }
    }
  }

  func unlock() async {
    do {
      open = try await LAContext().evaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, localizedReason: "Open your notes")
    } catch {
      said = "Still locked: \((error as NSError).domain) \((error as NSError).code)"
    }
  }
}
