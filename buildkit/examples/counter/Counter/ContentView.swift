import Steps
import SwiftUI
import Tally

struct ContentView: View {
    @State private var tally = Tally(step: Steps.standard)

    var body: some View {
        VStack(spacing: 16) {
            Image(.badge)
            Text(Greeting.text()).font(.title).foregroundStyle(.highlight)
            Text("Count: \(tally.count)")
            Button("Add") {
                tally.add()
            }
            .buttonStyle(.borderedProminent)
        }
        .padding()
    }
}

#Preview {
    ContentView()
}
