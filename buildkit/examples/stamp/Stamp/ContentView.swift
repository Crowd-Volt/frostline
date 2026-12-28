import SwiftUI

struct ContentView: View {
    var body: some View {
        VStack(spacing: 12) {
            Text(BuildStamp.text)               // Generated/BuildStamp.swift, which the scheme writes before each build
                .font(.title)
            Text(words)
                .foregroundStyle(.secondary)
        }
        .padding()
    }

    /// The first line of words.txt in Words.bundle, which the scheme builds before the app
    private var words: String {
        guard let bundle = Bundle.main.url(forResource: "Words", withExtension: "bundle").flatMap(Bundle.init(url:)),
              let file = bundle.url(forResource: "words", withExtension: "txt"),
              let text = try? String(contentsOf: file, encoding: .utf8) else { return "no words" }
        return String(text.prefix(while: { $0 != "\n" }))
    }
}
