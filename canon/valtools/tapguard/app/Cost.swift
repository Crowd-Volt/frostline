// What the ledger costs an app that starts a lot of work. tapguard://uikit/cost/TRY runs each kind of call many times, without a finger, and writes
// one line: nanoseconds a call, the middle of seven rounds.
import UIKit

enum Cost {
    static func middle(_ n: Int, _ round: (Int) -> Void) -> Int {
        let all = (0..<7).map { _ -> Double in let t = now(); round(n); return (now() - t) * 1e6 / Double(n) }
        return Int(all.sorted()[3])
    }
    /// Off the main thread, so that a long round is no hang.
    static func run(_ done: @escaping @Sendable (String) -> Void) {
        Thread.detachNewThread {
            let q = DispatchQueue(label: "cost"), many = DispatchQueue.global()
            let plain = middle(20000) { n in for _ in 0..<n { q.async {} }; q.sync {} }
            let spread = middle(20000) { n in let g = DispatchGroup(); for _ in 0..<n { many.async(group: g) {} }; g.wait() }
            let tasks = middle(5000) { n in let s = DispatchSemaphore(value: 0); for _ in 0..<n { Task.detached { s.signal() } }; for _ in 0..<n { s.wait() } }
            let threads = middle(200) { n in
                for _ in 0..<n { var t: pthread_t?; pthread_create(&t, nil, { _ in nil }, nil); if let t { pthread_join(t, nil) } }
            }
            let later = middle(2000) { n in
                let s = DispatchSemaphore(value: 0); for _ in 0..<n { q.asyncAfter(deadline: .now()) { s.signal() } }; for _ in 0..<n { s.wait() }
            }
            done("async \(plain) group \(spread) task \(tasks) thread \(threads) after \(later)")
        }
    }
}
