// Is a timer still let go that is valid when its thread, and so its run loop, ends? tapguard://uikit/leak/TRY makes twenty such threads and says
// how many of the timers' targets are gone two seconds later.
import Foundation

enum Leak {
    final class Target: NSObject { let gone: @Sendable () -> Void; init(_ gone: @escaping @Sendable () -> Void) { self.gone = gone }; @objc func fire() {}; deinit { gone() } }
    final class Count: @unchecked Sendable { let lock = NSLock(); var n = 0; func add() { lock.lock(); n += 1; lock.unlock() } }
    static func run(_ done: @escaping @Sendable (String) -> Void) {
        let count = Count()
        for _ in 0..<20 {
            Thread.detachNewThread {
                autoreleasepool {
                    let timer = Timer(timeInterval: 3600, target: Target { count.add() }, selector: #selector(Target.fire), userInfo: nil, repeats: true)
                    RunLoop.current.add(timer, forMode: .default)
                    RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.05))
                }
            }
        }
        DispatchQueue.global().asyncAfter(deadline: .now() + 2) { done("gone \(count.n) of 20") }
    }
}
