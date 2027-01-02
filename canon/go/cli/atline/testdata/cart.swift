struct Item { var name: String; var price: Double }

final class Cart {
  var items: [Item] = []
  func add(_ item: Item, times: Int) -> Double {
    var sum = 0.0
    for n in 0..<times {
      let price = item.price * Double(n + 1)
      sum += price
      items.append(item)
    }
    return sum
  }
  func later(_ name: String) async -> Int {
    let length = name.count
    await Task.yield()
    return length * 2
  }
}

func plain<T>(_ value: T) -> T {
  let copy = value
  return copy
}
