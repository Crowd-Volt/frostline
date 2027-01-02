import Foundation
import SwiftUI

// Work whose shares are known, for profile_try.py. Each function turns the same small wheel, 6, 3 and 1 times as often, and adds up the time it
// took by the app's own clock; the app writes the sums to its log.
nonisolated(unsafe) var sink: UInt64 = 1
nonisolated(unsafe) var took = [Double](repeating: 0, count: 3)
let unit = 2_000_000

@inline(__always) func wheel(_ turns: Int) {
  var x = sink | 1
  for _ in 0..<turns { x = x &* 6364136223846793005 &+ 1442695040888963407; x ^= x >> 17 }
  sink = x
}
func now() -> Double { Double(clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW)) / 1e6 }
@inline(never) func sixty() { let a = now(); wheel(6 * unit); took[0] += now() - a }
@inline(never) func thirty() { let a = now(); wheel(3 * unit); took[1] += now() - a }
@inline(never) func ten() -> Int { let a = now(); wheel(unit); took[2] += now() - a; return Int(sink & 7) }
@inline(never) func busyStall() { let a = now(); while now() - a < 200 { wheel(1000) } }
@inline(never) func sleepingStall() { usleep(200_000); sink &+= 1 }      // work after it: a call that comes last leaves no frame of its caller

// Threads that live for a moment: some hundred a second, each three calls deep, gone before anybody can look twice.
nonisolated(unsafe) var short = false
nonisolated(unsafe) var born = 0
@inline(never) func shortInner() { wheel(unit / 8); sink &+= 1 }
@inline(never) func shortMiddle() { shortInner(); sink &+= 1 }
@inline(never) func shortOuter() { shortMiddle(); sink &+= 1 }
func shortThreads() {
  Thread.detachNewThread {
    while short {
      for _ in 0..<2 { Thread.detachNewThread { shortOuter() } }
      born += 2
      if born % 1000 == 0 { NSLog("PROFILETRY born %d", born) }
      usleep(3000)
    }
  }
}

struct Wheel: View {      // the tenth part: called by SwiftUI, on the main thread
  let turn: Int
  var body: some View { Text("turn \(turn), \(ten())").monospacedDigit() }
}

final class Work: ObservableObject {
  @Published var turn = 0
  @Published var on = false
  @Published var threads = false
  private var clock: Timer?

  func start() {
    clock = Timer.scheduledTimer(withTimeInterval: 0.05, repeats: true) { [self] _ in
      guard on else { return }
      turn += 1
      if turn % 40 == 0 { NSLog("PROFILETRY took %.1f %.1f %.1f", took[0], took[1], took[2]) }
      DispatchQueue.global().async { sixty(); thirty() }
    }
  }
}

@main struct Try: App {
  @StateObject private var work = Work()

  var body: some Scene {
    WindowGroup {
      VStack(spacing: 24) {
        if work.on { Wheel(turn: work.turn) } else { Text("nothing") }
        Button(work.on ? "Stop" : "Work") { work.on.toggle() }
        Button(work.threads ? "No more threads" : "Short threads") {
          work.threads.toggle()
          short = work.threads
          if short { shortThreads() }
        }
        Button("Hold busy") { later(busyStall) }
        Button("Hold asleep") { later(sleepingStall) }
      }
      .onAppear { work.start() }
    }
  }

  // Not in the touch itself: its own work would be part of the stall.
  func later(_ hold: @escaping () -> Void) { DispatchQueue.main.asyncAfter(deadline: .now() + 0.7, execute: hold) }
}
