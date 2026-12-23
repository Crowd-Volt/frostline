// How long does a pause take? Every way an app waits, 1 s and 10 ms, and a timeout against work, each measured with mach_absolute_time.
// A pause may not end early, and not more than 0.25 s late. The app shows one line a row and, at the end, "PAUSES RIGHT" or
// "PAUSES WRONG: n" and "DONE". run.py starts it on a phone and reads the lines (README.md here).
import SwiftUI

private let ticksPerSecond: Double = {
    var base = mach_timebase_info_data_t()
    mach_timebase_info(&base)
    return 1e9 * Double(base.denom) / Double(base.numer)
}()
private func now() -> Double { Double(mach_absolute_time()) / ticksPerSecond }

@MainActor @Observable final class Pauses {
    struct Row: Identifiable {
        let id: Int
        let text: String
        let right: Bool
    }
    private(set) var rows: [Row] = []
    private(set) var verdict = ""

    private func row(_ name: String, _ wanted: Double, _ took: Double, _ ended: String? = nil) {
        let right = took >= wanted - 0.0005 && took <= wanted + 0.25 && ended != "wrong"
        rows.append(Row(id: rows.count, text: String(format: "%@ | %.3f | %.3f | %@", name, wanted, took, right ? "right" : "WRONG"), right: right))
    }

    private func measure(_ name: String, _ wanted: Double, _ pause: () async throws -> Void) async {
        let start = now()
        do { try await pause() } catch { return row(name + " threw \(error)", wanted, 0) }
        row(name, wanted, now() - start)
    }

    /// The first of two tasks that ends: work that takes WORK seconds, or a timeout after LIMIT. True: the work.
    nonisolated private func race(work: Double, limit: Double) async -> Bool {
        await withTaskGroup(of: Bool.self) { group in
            group.addTask { try? await Task.sleep(for: .seconds(work)); return true }
            group.addTask { try? await Task.sleep(for: .seconds(limit)); return false }
            let first = await group.next()!
            group.cancelAll()
            return first
        }
    }

    func run() async {
        // the first frames are not what this looks at; the wait itself uses none of the ways below
        await withCheckedContinuation { (c: CheckedContinuation<Void, Never>) in Thread.detachNewThread { usleep(1_500_000); c.resume() } }
        for wanted in [1.0, 0.01] {
            await measure("Task.sleep nanoseconds", wanted) { try await Task.sleep(nanoseconds: UInt64(wanted * 1e9)) }
            await measure("Task.sleep for", wanted) { try await Task.sleep(for: .seconds(wanted)) }
            await measure("ContinuousClock", wanted) { let c = ContinuousClock(); try await c.sleep(until: c.now.advanced(by: .seconds(wanted)), tolerance: nil) }
            await measure("SuspendingClock", wanted) { let c = SuspendingClock(); try await c.sleep(until: c.now.advanced(by: .seconds(wanted)), tolerance: nil) }
            await measure("off the main actor", wanted) { await Task.detached { try? await Task.sleep(for: .seconds(wanted)) }.value }
            await measure("asyncAfter main", wanted) { await withCheckedContinuation { c in DispatchQueue.main.asyncAfter(deadline: .now() + wanted) { c.resume() } } }
            await measure("asyncAfter global", wanted) { await withCheckedContinuation { c in DispatchQueue.global().asyncAfter(deadline: .now() + wanted) { c.resume() } } }
            await measure("asyncAfter wall clock", wanted) { await withCheckedContinuation { c in DispatchQueue.global().asyncAfter(wallDeadline: .now() + wanted) { c.resume() } } }
            await measure("DispatchSource timer", wanted) {
                let timer = DispatchSource.makeTimerSource(queue: .global())
                await withCheckedContinuation { c in timer.setEventHandler { timer.cancel(); c.resume() }; timer.schedule(deadline: .now() + wanted); timer.activate() }
            }
            await measure("Timer", wanted) { await withCheckedContinuation { c in _ = Timer.scheduledTimer(withTimeInterval: wanted, repeats: false) { _ in c.resume() } } }
            await measure("semaphore timeout", wanted) {
                await withCheckedContinuation { c in DispatchQueue.global().async { _ = DispatchSemaphore(value: 0).wait(timeout: .now() + wanted); c.resume() } }
            }
            await measure("Thread.sleep", wanted) { await withCheckedContinuation { c in Thread.detachNewThread { Thread.sleep(forTimeInterval: wanted); c.resume() } } }
            var start = now()
            var work = await race(work: 3, limit: wanted)
            row("timeout before the work ends", wanted, now() - start, work ? "wrong" : nil)
            start = now()
            work = await race(work: wanted, limit: 3)
            row("work ends before the timeout", wanted, now() - start, work ? nil : "wrong")
        }
        let clock = ContinuousClock(), suspending = SuspendingClock(), a = clock.now, b = suspending.now, start = now()
        await withCheckedContinuation { (c: CheckedContinuation<Void, Never>) in Thread.detachNewThread { usleep(1_000_000); c.resume() } }
        let took = now() - start
        for (name, went) in [("ContinuousClock counts", a.duration(to: clock.now)), ("SuspendingClock counts", b.duration(to: suspending.now))] {
            let seconds = Double(went.components.seconds) + Double(went.components.attoseconds) / 1e18
            row(name, 1, seconds, abs(seconds - took) < 0.05 ? nil : "wrong")
        }
        let wrong = rows.filter { !$0.right }.count
        verdict = wrong == 0 ? "PAUSES RIGHT" : "PAUSES WRONG: \(wrong)"
        print(rows.map(\.text).joined(separator: "\n"), verdict, separator: "\n")
    }
}

@main struct PausesApp: App {
    @State private var pauses = Pauses()
    var body: some Scene {
        WindowGroup {
            VStack(alignment: .leading, spacing: 3) {
                ForEach(pauses.rows) { Text($0.text).font(.system(size: 11)).foregroundStyle($0.right ? Color.primary : Color.red) }
                Text(pauses.verdict).font(.headline)
                if !pauses.verdict.isEmpty { Text("DONE").font(.headline) }
            }
            .padding(.horizontal, 12)
            .task { await pauses.run() }
        }
    }
}
