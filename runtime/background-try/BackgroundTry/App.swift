import BackgroundTasks
import SwiftUI

// Five background tasks, as an app registers them. Each line on the screen says what its handler got and did; background_try.py reads them.
@MainActor final class Work: ObservableObject {
  static let it = Work()
  @Published var said = ["clean": "-", "ends": "-", "refresh": "-", "slow": "-", "stuck": "-", "submit": "-"]
  private var held: BGTask?

  func register() {
    add("refresh") { task in      // fetches, and is done with success
      self.said["refresh"] = "ran as \(type(of: task))"
      DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { task.setTaskCompleted(success: true) }
    }
    add("clean") { task in      // another kind, done at once and without success
      self.said["clean"] = task is BGProcessingTask ? "ran as BGProcessingTask" : "another kind: \(type(of: task))"
      task.setTaskCompleted(success: false)
    }
    add("slow") { task in      // works until iOS says that its time is over
      self.said["slow"] = "works"
      task.expirationHandler = {
        DispatchQueue.main.async { self.said["slow"] = "stopped in time" }
        task.setTaskCompleted(success: false)
      }
    }
    add("ends") { _ in      // another mistake: its work brings the app down
      self.said["ends"] = "ran"
      DispatchQueue.main.asyncAfter(deadline: .now() + 0.7) { exit(3) }
    }
    add("stuck") { task in      // the mistake: nobody says that it is done, and nobody listens when its time is over
      self.said["stuck"] = "ran"
      self.held = task
    }
  }
  private func add(_ name: String, _ work: @escaping @MainActor (BGTask) -> Void) {
    BGTaskScheduler.shared.register(forTaskWithIdentifier: "dev.frostline.BackgroundTry." + name, using: .main) { task in MainActor.assumeIsolated { work(task) } }
  }
  func submit() {
    do {
      try BGTaskScheduler.shared.submit(BGAppRefreshTaskRequest(identifier: "dev.frostline.BackgroundTry.refresh"))
      said["submit"] = "taken"
    } catch { said["submit"] = "refused with \((error as NSError).code)" }
  }
}

@main struct BackgroundTry: App {
  @StateObject private var work = Work.it
  init() { Work.it.register() }
  var body: some Scene {
    WindowGroup {
      VStack(alignment: .leading, spacing: 14) { ForEach(work.said.keys.sorted(), id: \.self) { Text("\($0): \(work.said[$0] ?? "")") } }.onAppear { work.submit() }
    }
  }
}
