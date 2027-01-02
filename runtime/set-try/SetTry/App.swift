import SwiftUI

final class Model: ObservableObject {
  @Published var volume = 0.3
  @Published var stars = 2.0
  @Published var wifi = false
  @Published var count = 1
  @Published var fruit = "Pear"
  @Published var size = "M"
  @Published var due = Date(timeIntervalSince1970: 1_800_000_000)
  @Published var edits = 0
}
let fruits = ["Apple", "Banana", "Cherry", "Date", "Elderberry", "Fig", "Grape", "Pear", "Quince"]

@main struct SetTry: App {
  @StateObject private var m = Model()
  var body: some Scene {
    WindowGroup {
      VStack(spacing: 8) {
        Text("volume \(m.volume, specifier: "%.3f") stars \(m.stars, specifier: "%.0f") edits \(m.edits)").accessibilityIdentifier("said")
        Text("\(m.fruit) \(m.size) \(m.count) \(m.wifi ? "on" : "off")").accessibilityIdentifier("said2")
        Text(m.due.formatted(date: .numeric, time: .shortened)).accessibilityIdentifier("due")
        Slider(value: $m.volume, in: 0...1) { Text("Volume") } onEditingChanged: { _ in m.edits += 1 }
        Slider(value: $m.stars, in: 0...5, step: 1) { Text("Stars") }
        Toggle("Wifi", isOn: $m.wifi)
        Stepper("Count", value: $m.count, in: 0...20)
        Picker("Size", selection: $m.size) { ForEach(["S", "M", "L"], id: \.self) { Text($0) } }.pickerStyle(.segmented)
        Picker("Fruit", selection: $m.fruit) { ForEach(fruits, id: \.self) { Text($0) } }.pickerStyle(.wheel).frame(height: 130)
        DatePicker("Due", selection: $m.due).datePickerStyle(.compact)
        DatePicker("Wheel", selection: $m.due).datePickerStyle(.wheel).frame(height: 150)
      }.padding()
    }
  }
}
