import SwiftUI

struct Item { var name: String; var price: Double; var tags: [String] = [] }
final class Cart: ObservableObject {
  @Published var items: [Item] = [Item(name: "tea", price: 2.5, tags: ["hot"])]
  var note: String? = nil
  func add(_ item: Item, times: Int) -> Double {
    var sum = 0.0
    for n in 0..<times {
      let price = item.price * Double(n + 1)
      sum += price
      items.append(item)
    }
    note = "added \(times)"
    return sum
  }
  func later(_ name: String) async -> Int {
    let length = name.count
    try? await Task.sleep(nanoseconds: 1_000_000)
    let twice = length * 2
    return twice
  }
}
private struct Hidden { let x = 7 }
func generic<T>(_ value: T) -> String {
  let hidden = Hidden()
  let said = "\(value)"
  return said + "\(hidden.x)"
}
@main struct LineTryApp: App {
  @StateObject var cart = Cart()
  var body: some Scene { WindowGroup { VStack(spacing: 30) {
    Button("Add") { let got = cart.add(Item(name: "milk", price: 1.25), times: 3); print(got) }
    Button("Later") { Task { print(await cart.later("bread")) } }
    Button("Generic") { print(generic(5)) }
    Text("\(cart.items.count) items")
  } } }
}
