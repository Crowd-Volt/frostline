import Shared
import SwiftUI

@main
struct TallyApp: App {
    var body: some Scene {
        WindowGroup {
            TallyView()
        }
    }
}

struct TallyView: View {
    @State private var tally = Tally()
    @State private var words = Tally().words()

    var body: some View {
        VStack(spacing: 24) {
            Text(words)
                .font(.title2)
            Button("Add one") {
                tally.add()
                words = tally.words()
            }
            .buttonStyle(.borderedProminent)
            Text("Kotlin runs on \(System_iosKt.system())")
                .foregroundStyle(.secondary)
        }
        .padding()
    }
}
