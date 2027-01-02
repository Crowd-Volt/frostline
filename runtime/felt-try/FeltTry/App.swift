import AudioToolbox
import CoreHaptics
import SwiftUI

// What an app lets a person feel, each by its own button. felt_try.py presses them.
@main struct FeltTryApp: App {
  @StateObject var state = State_()
  var body: some Scene {
    WindowGroup {
      VStack(spacing: 14) {
        Button("Impact") { UIImpactFeedbackGenerator(style: .rigid).impactOccurred(intensity: 0.5) }
        Button("Heavy") { UIImpactFeedbackGenerator(style: .heavy).impactOccurred() }
        Button("Success") { UINotificationFeedbackGenerator().notificationOccurred(.success) }
        Button("Selection") { UISelectionFeedbackGenerator().selectionChanged() }
        Button("SwiftUI") { state.count += 1 }.felt(state.count)
        Button("Vibrate") { AudioServicesPlaySystemSound(kSystemSoundID_Vibrate) }
        Text("Core Haptics: \(CHHapticEngine.capabilitiesForHardware().supportsHaptics ? "yes" : "no")")
        Toggle("Switch", isOn: $state.on)
        Picker("Wheel", selection: $state.wheel) { ForEach(0..<20) { Text("\($0)") } }.pickerStyle(.wheel)
      }.padding()
    }
  }
}

final class State_: ObservableObject {
  @Published var count = 0
  @Published var on = false
  @Published var wheel = 5
}

extension View {
  @ViewBuilder func felt(_ count: Int) -> some View {
    if #available(iOS 17, *) { sensoryFeedback(.warning, trigger: count) } else { self }
  }
}
