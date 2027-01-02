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
  @Published var tempo = 30.0
  @Published var distance = 200.0
}
let fruits = ["Apple", "Banana", "Cherry", "Date", "Elderberry", "Fig", "Grape", "Pear", "Quince"]

@main struct SetTry: App {
  @StateObject private var m = Model()
  var body: some Scene {
    WindowGroup {
      if CommandLine.arguments.contains("numbers") { numbers } else { all }
    }
  }
  // two sliders that say their value as the device's region writes it: "12,5 %" in Germany, "1,000" in the United States
  private var numbers: some View {
    VStack(spacing: 24) {
      Text("tempo \(m.tempo, specifier: "%.2f") distance \(m.distance, specifier: "%.2f")")
      Slider(value: $m.tempo, in: 0...100) { Text("Tempo") }.accessibilityValue((m.tempo / 100).formatted(.percent.precision(.fractionLength(1))))
      Slider(value: $m.distance, in: 0...2000, step: 50) { Text("Distance") }.accessibilityValue(m.distance.formatted(.number.precision(.fractionLength(0))))
    }.padding()
  }
  private var all: some View {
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
