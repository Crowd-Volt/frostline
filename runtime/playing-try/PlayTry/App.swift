import MediaPlayer
import SwiftUI

// A player without sound: what it says of itself to the lock screen, and the buttons that it takes from there.
@MainActor final class Player: ObservableObject {
  @Published var said = "-"
  @Published var track = 0
  @Published var plays = false
  let titles = ["Morning", "Noon", "Evening"]

  init() {
    let c = MPRemoteCommandCenter.shared()
    c.playCommand.addTarget { [self] _ in plays = true; told("play"); return .success }
    c.pauseCommand.addTarget { [self] _ in plays = false; told("pause"); return .success }
    c.nextTrackCommand.addTarget { [self] _ in
      guard track < titles.count - 1 else { told("no next"); return .noSuchContent }
      track += 1; told("next"); return .success
    }
    c.changePlaybackPositionCommand.addTarget { [self] e in
      told("to \((e as? MPChangePlaybackPositionCommandEvent)?.positionTime ?? -1)"); return .success
    }
    c.skipForwardCommand.preferredIntervals = [15]
    c.skipForwardCommand.addTarget { [self] e in told("skip \((e as? MPSkipIntervalCommandEvent)?.interval ?? -1)"); return .success }
    c.previousTrackCommand.isEnabled = false
  }
  func told(_ what: String) { said = what; show() }
  func show() {
    MPNowPlayingInfoCenter.default().nowPlayingInfo = [
      MPMediaItemPropertyTitle: titles[track], MPMediaItemPropertyArtist: "The Clocks", MPMediaItemPropertyPlaybackDuration: 180.0,
      MPNowPlayingInfoPropertyElapsedPlaybackTime: 12.0, MPNowPlayingInfoPropertyPlaybackRate: plays ? 1.0 : 0.0,
    ]
  }
}

@main struct PlayTryApp: App {
  @StateObject var player = Player()
  var body: some Scene { WindowGroup { VStack(spacing: 30) {
    Button("Start") { player.plays = true; player.told("started") }
    Text("said \(player.said)")
    Text(player.plays ? "plays \(player.titles[player.track])" : "silent")
  } } }
}
