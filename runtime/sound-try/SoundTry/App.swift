import AVFoundation
import SwiftUI

// A tone of 0.3 s whenever the square jumps: sound and picture of a recording must agree.
final class Beep: ObservableObject {
  @Published var right = false
  let engine = AVAudioEngine(), player = AVAudioPlayerNode()
  let format = AVAudioFormat(standardFormatWithSampleRate: 44100, channels: 1)!
  func start() {
    engine.attach(player)
    engine.connect(player, to: engine.mainMixerNode, format: format)
    try? engine.start()
    player.play()
  }
  func jump() {
    let n = AVAudioFrameCount(44100 * 0.3), b = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: n)!
    b.frameLength = n
    for i in 0..<Int(n) { b.floatChannelData![0][i] = 0.5 * sin(Float(i) * 2 * .pi * 880 / 44100) }
    player.scheduleBuffer(b)
    right.toggle()
  }
}

@main struct Try: App {
  @StateObject private var beep = Beep()
  var body: some Scene {
    WindowGroup {
      VStack(spacing: 60) {
        HStack { if beep.right { Spacer() }; Rectangle().fill(.red).frame(width: 120, height: 120); if !beep.right { Spacer() } }
        Button("Jump") { beep.jump() }.font(.largeTitle)
      }
      .onAppear { beep.start() }
    }
  }
}
