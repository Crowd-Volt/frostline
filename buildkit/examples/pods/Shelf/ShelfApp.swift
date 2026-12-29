import Stones
import SwiftUI

@main
struct ShelfApp: App {
    @State private var shown = 0
    private let stones = (try? Stone.all()) ?? []

    var body: some Scene {
        WindowGroup {
            VStack(spacing: 16) {
                Text("From a pod").font(.title)
                ForEach(stones.prefix(shown), id: \.name) { stone in
                    Text("\(stone.name), \(stone.weight)")
                }
                Button("Put a stone") { shown = min(shown + 1, stones.count) }
            }
        }
    }
}
