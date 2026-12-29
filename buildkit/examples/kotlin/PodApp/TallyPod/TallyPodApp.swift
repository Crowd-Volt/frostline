import Counted
import SwiftUI

@main
struct TallyPodApp: App {
    var body: some Scene {
        WindowGroup {
            WordsView()
        }
    }
}

struct WordsView: View {
    @State private var text = "one two three"

    var body: some View {
        VStack(spacing: 24) {
            Text(CountedKt.inWords(text: text))
                .font(.title2)
            Text(text)
            Button("Add a word") {
                text += " more"
            }
            .buttonStyle(.borderedProminent)
        }
        .padding()
    }
}
