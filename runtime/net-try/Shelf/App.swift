// Shelf: a list from a server in its five states: on its way, there, empty, refused and not reached. The server is runtime/net-try/server.py.
import SwiftUI

struct Item: Decodable, Identifiable { let id: Int; let name: String }
struct Page: Decodable { let items: [Item] }
struct Refused: LocalizedError {
    let status: Int
    var errorDescription: String? { "The server answered \(status)." }
}

enum Phase { case loading, there([Item]), failed(String) }

@main struct ShelfApp: App {
    var body: some Scene { WindowGroup { ShelfView() } }
}

struct ShelfView: View {
    @State private var phase = Phase.loading

    var body: some View {
        NavigationStack {
            Group {
                switch phase {
                case .loading: ProgressView("Loading your shelf")
                case .there(let items) where items.isEmpty:
                    ContentUnavailableView("Nothing here yet", systemImage: "books.vertical", description: Text("What you add shows up on this shelf."))
                case .there(let items): List(items) { Text($0.name) }
                case .failed(let why):
                    ContentUnavailableView {
                        Label("Your shelf did not load", systemImage: "wifi.exclamationmark")
                    } description: { Text(why) } actions: { Button("Try again") { Task { await load() } } }
                }
            }
            .navigationTitle("Shelf")
            .toolbar { Button("Reload") { Task { await load() } } }
        }
        .task { await load() }
    }

    private func load() async {
        phase = .loading
        do {
            let (data, response) = try await URLSession.shared.data(from: URL(string: "http://127.0.0.1:17490/list")!)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            guard status == 200 else { throw Refused(status: status) }
            phase = .there(try JSONDecoder().decode(Page.self, from: data).items)
        } catch { phase = .failed(error.localizedDescription) }
    }
}
