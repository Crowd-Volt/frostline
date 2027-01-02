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
// What a look must not disturb: each of these ended the app, or hung it, when its own `description` was asked.
final class Locked: CustomStringConvertible {
  let lock = NSLock()
  var n = 0
  var description: String { lock.lock(); defer { lock.unlock() }; return "Locked \(n)" }
  func add() -> Int {
    lock.lock()
    n += 1
    lock.unlock()
    return n
  }
}
final class Shared { static let one = Shared(); var count = 0 }
struct Owner: CustomStringConvertible { var n = 7; var description: String { "Owner \(Shared.one.count)" } }
func bump(_ c: inout Int, _ o: Owner) {
  c += 1
}
func work(_ id: Int, _ n: Int) -> Int {
  let twice = n * 2
  let sum = twice + id
  return sum
}
/// Four threads at once come by 400 times each, and add up what work() gives.
func threads() -> Int {
  var sums = [0, 0, 0, 0]
  let group = DispatchGroup(), lock = NSLock()
  for id in 1...4 {
    group.enter()
    Thread.detachNewThread {
      var s = 0
      for n in 0..<400 { s += work(id, n); usleep(50) }
      lock.withLock { sums[id - 1] = s }
      group.leave()
    }
  }
  group.wait()
  return sums.reduce(0, +)
}
func fall(_ at: Int) -> Int {
  let place = UnsafePointer<Int>(bitPattern: at * 8 + 64)!
  return place.pointee
}
@main struct LineTryApp: App {
  @StateObject var cart = Cart()
  @State var said = "nothing"
  let locked = Locked()
  var body: some Scene { WindowGroup { VStack(spacing: 30) {
    Button("Add") { let got = cart.add(Item(name: "milk", price: 1.25), times: 3); print(got) }
    Button("Later") { Task { print(await cart.later("bread")) } }
    Button("Generic") { print(generic(5)) }
    Button("Locked") { said = "locked \(locked.add())" }
    Button("Inout") { bump(&Shared.one.count, Owner()); said = "inout \(Shared.one.count)" }
    Button("Threads") { said = "threads \(threads())" }
    Button("Fall") { said = "fall \(fall(1))" }
    Text("\(cart.items.count) items")
    Text(said)
  } } }
}
