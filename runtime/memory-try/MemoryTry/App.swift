import Combine
import JavaScriptCore
import ObjectiveC
import SwiftUI
import UIKit

// What memory_try.py looks at. Each button loses one thing of a known size (1), or piles one up (3). "Odd" makes the things that only look lost (2): each
// is held in one odd place and nowhere else.
func bytes(_ n: Int) -> [UInt8] { [UInt8](repeating: 1, count: n) }
// An optimised build leaves out an object nobody uses and puts one nobody gives away on the stack; given to this, it is a real one in the heap.
@inline(never) @_optimize(none) func real<T: AnyObject>(_ object: T) -> T { object }

// 1. Lost
final class RingLeft { var right: RingRight?; let load = bytes(10_000) }
final class RingRight { var left: RingLeft?; let load = bytes(20_000) }
final class SelfHolder {
  var action: (() -> Void)?
  let load = bytes(30_000)
  init() { action = { print(self.load.count) } }
}
final class Subscriber: ObservableObject {
  @Published var number = 0
  var bag = Set<AnyCancellable>()
  let load = bytes(40_000)
  init() { $number.sink { if $0 > 1000 { print(self.load.count) } }.store(in: &bag) }
}
final class LostPage: UIViewController { var helper: LostHelper?; let load = bytes(50_000) }
final class LostHelper: NSObject { var delegate: LostPage?; init(_ d: LostPage) { delegate = d } }
final class LostView: UIView { let load = bytes(45_000) }      // lost with what is attached to it: that lies in a table of the runtime, and its layer leads back to it
final class GivenAway { let load = bytes(60_000) }
final class WatchedRing { var me: WatchedRing?; let load = bytes(80_000) }      // lost, though a living object looks at it through a weak reference
final class WatchedPage: UIViewController { var me: WatchedPage?; let load = bytes(90_000) }      // the same with an Objective-C class: its weak references work differently
final class Watcher { weak var ring: WatchedRing?; weak var page: WatchedPage? }

@MainActor var watchers: [Watcher] = []

@MainActor func lose(_ what: String) {
  switch what {
  case "Ring": let a = RingLeft(), b = RingRight(); a.right = b; b.left = a
  case "Closure": _ = SelfHolder()
  case "Combine": _ = Subscriber()
  case "Controller": let p = LostPage(); p.helper = LostHelper(p)
  case "View":
    let v = LostView(), inner = UIImageView(); v.addSubview(inner); objc_setAssociatedObject(v, &associationKey, inner.layer, .OBJC_ASSOCIATION_RETAIN); objc_setAssociatedObject(inner, &associationKey, [v.layer], .OBJC_ASSOCIATION_RETAIN); _ = Unmanaged.passRetained(v)
  case "Given": _ = Unmanaged.passRetained(real(GivenAway()))
  case "Watched":
    let w = Watcher(), r = WatchedRing(), p = WatchedPage(); r.me = r; p.me = p; w.ring = r; w.page = p; watchers.append(w)
  default: break
  }
}

// 3. Piled up: the run loop and the notification centre still hold what should be gone
final class ClosedPage {
  let load = bytes(100_000)
  init() {
    Timer.scheduledTimer(withTimeInterval: 5000, repeats: true) { _ in print(self.load.count) }
    NotificationCenter.default.addObserver(forName: .init("never"), object: nil, queue: nil) { _ in print(self.load.count) }
  }
}

// 2. Held, but only just
final class OddDelegate { let load = bytes(1_000) }
final class OddOwner { weak var delegate: OddDelegate?; let load = bytes(1_000) }
final class OddInEnum { let load = bytes(1_000) }
final class OddIndirect { let load = bytes(1_000) }
final class OddAssociated { let load = bytes(1_000) }
final class OddAssigned { let load = bytes(1_000) }      // attached by "assign": held by nobody, so this one is lost, though its address stands in the table
final class OddInMap { let load = bytes(1_000) }
final class OddInBlock { let load = bytes(1_000) }
final class OddInTask { let load = bytes(1_000) }
final class OddOnStack { let load = bytes(1_000) }
final class OddInTimer { let load = bytes(1_000) }
final class OddCached { let load = bytes(1_000) }
final class OddThreadLocal { let load = bytes(1_000) }
final class OddInRawMemory { let load = bytes(1_000) }
final class OddInThreadDictionary { let load = bytes(1_000) }
final class OddInAny { let load = bytes(1_000) }
final class OddInCache { let load = bytes(1_000) }      // NSCache packs its table: the addresses stand at odd places
final class OddInScript: NSObject { let load = bytes(1_000) }      // JavaScriptCore keeps it in memory of its own allocator, which must not be asked while all threads stand still
final class OddInSource { let load = bytes(1_000) }      // work that waits, in libdispatch's own memory
final class OddInGroup { let load = bytes(1_000) }
final class OddInSuspended { let load = bytes(1_000) }
final class OddBesideClosed { let load = bytes(1_000) }      // held from the open half of a block whose other half the app has closed to everybody
enum Spare { case one(OddInEnum), two(OddInEnum), three(OddInEnum), nothing }
indirect enum Boxed { case end, more(OddIndirect, Boxed) }

nonisolated(unsafe) var spare = Spare.nothing
nonisolated(unsafe) var boxed = Boxed.end
nonisolated(unsafe) var delegates: [OddDelegate] = []
nonisolated(unsafe) var owners: [OddOwner] = []
nonisolated(unsafe) var map = NSMapTable<NSString, AnyObject>.strongToStrongObjects()
nonisolated(unsafe) var cache: [String: OddCached] = [:]
nonisolated(unsafe) var raw: UnsafeMutablePointer<() -> Void>?
nonisolated(unsafe) var anything: Any = 0
nonisolated(unsafe) let associationHolder = NSObject()
nonisolated(unsafe) var associationKey: UInt8 = 0
nonisolated(unsafe) var assignedKey: UInt8 = 0
nonisolated(unsafe) var threadKey = pthread_key_t()
nonisolated(unsafe) let system = NSCache<NSString, OddInCache>()
nonisolated(unsafe) var script: JSContext?
nonisolated(unsafe) var source: DispatchSourceTimer?
nonisolated(unsafe) let group = DispatchGroup()
nonisolated(unsafe) let suspended = DispatchQueue(label: "never")
nonisolated(unsafe) var halfClosed: UnsafeMutableRawPointer?
nonisolated(unsafe) var hurry = false
// Threads that live for a moment, some hundred a second, and with each a large block that is taken and given back
func shortThreads() {
  Thread.detachNewThread {
    while hurry {
      for _ in 0..<2 { Thread.detachNewThread { var b = bytes(300_000); b[7] = 2; real(OddDelegate()).load.forEach { b[8] &+= $0 } } }
      usleep(3000)
    }
  }
}
let forever = DispatchSemaphore(value: 0)

@inline(never) func waitWithALocal() { let mine = real(OddOnStack()); forever.wait(); withExtendedLifetime(mine) {} }

@MainActor func makeOdd() {
  let d = OddDelegate(), o = OddOwner(); o.delegate = d; delegates.append(d); owners.append(o)
  spare = .three(OddInEnum())
  boxed = .more(OddIndirect(), .more(OddIndirect(), .end))
  objc_setAssociatedObject(associationHolder, &associationKey, OddAssociated(), .OBJC_ASSOCIATION_RETAIN)
  objc_setAssociatedObject(associationHolder, &assignedKey, Unmanaged.passRetained(OddAssigned()).takeUnretainedValue(), .OBJC_ASSOCIATION_ASSIGN)
  map.setObject(OddInMap(), forKey: "x")
  let b = OddInBlock(); DispatchQueue.global().asyncAfter(deadline: .now() + 5000) { print(b.load.count) }
  Task.detached { let t = real(OddInTask()); try? await Task.sleep(for: .seconds(5000)); print(real(t).load.count) }
  Thread { waitWithALocal() }.start()
  var context = CFRunLoopTimerContext(version: 0, info: Unmanaged.passRetained(OddInTimer()).toOpaque(), retain: nil, release: nil, copyDescription: nil)
  CFRunLoopAddTimer(CFRunLoopGetMain(), CFRunLoopTimerCreate(nil, CFAbsoluteTimeGetCurrent() + 5000, 5000, 0, 0, { _, _ in }, &context), .commonModes)
  cache["x"] = OddCached()
  pthread_key_create(&threadKey, nil); pthread_setspecific(threadKey, Unmanaged.passRetained(OddThreadLocal()).toOpaque())
  let r = OddInRawMemory(); raw = .allocate(capacity: 1); raw!.initialize(to: { print(r.load.count) })
  posix_memalign(&halfClosed, 16384, 65536); halfClosed!.storeBytes(of: Unmanaged.passRetained(OddBesideClosed()).toOpaque(), as: UnsafeMutableRawPointer.self)
  mprotect(halfClosed! + 32768, 32768, PROT_NONE)
  Thread.current.threadDictionary["x"] = OddInThreadDictionary()
  anything = OddInAny()
  let s = OddInSource(); source = DispatchSource.makeTimerSource(); source!.setEventHandler { print(s.load.count) }; source!.schedule(deadline: .now() + 5000); source!.resume()
  let g = OddInGroup(); group.enter(); group.notify(queue: .global()) { print(g.load.count) }
  let q = OddInSuspended(); suspended.suspend(); suspended.async { print(q.load.count) }
  for i in 0..<12 { system.setObject(OddInCache(), forKey: "https://example.com/\(i)" as NSString) }
  script = JSContext(); script!.setObject(OddInScript(), forKeyedSubscript: "held" as NSString); script!.evaluateScript("var many = []; for (var i = 0; i < 20000; i++) many.push({ n: i, held: held })")
}

// 4. Given back at a memory warning
final class Pictures: NSObject {
  var load: [UInt8]? = bytes(20_000_000)
  override init() {
    super.init()
    NotificationCenter.default.addObserver(self, selector: #selector(warned), name: UIApplication.didReceiveMemoryWarningNotification, object: nil)
  }
  @objc func warned() { load = nil }
}
@MainActor var pictures: Pictures?

// 5. Three blocks so large that the walk through them takes longer than an app may stand still. 3 GB each by address, the same 16 MB behind all of it. As
// soon as the app runs again after such a look it closes them, as another app would give them back
nonisolated(unsafe) var large: [UnsafeMutableRawPointer] = []
func makeLarge() {
  let size = 3 << 30, piece = 16 << 20, name = NSTemporaryDirectory() + "large", file = open(name, O_RDWR | O_CREAT, 0o600)
  unlink(name)
  ftruncate(file, off_t(piece))
  for _ in 0..<3 {
    let at = malloc(size)!
    for offset in stride(from: 0, to: size, by: piece) { mmap(at + offset, piece, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_FIXED, file, 0) }
    large.append(at)
  }
  for i in 0..<(piece / 8) { (large[0] + i * 8).storeBytes(of: UInt(bitPattern: large[i % 3]) &+ UInt(i * 8), as: UInt.self) }
  close(file)
  Thread.detachNewThread {
    var last = clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW)
    while true {
      usleep(1000)
      let now = clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW)
      if now - last > 5_000_000_000 { break }
      last = now
    }
    large.forEach { mprotect($0, size, PROT_NONE) }
  }
}

final class Count: ObservableObject { @Published var made = 0 }

@main struct Try: App {
  @StateObject private var count = Count()
  let names = ["Ring", "Closure", "Combine", "Controller", "View", "Given", "Watched"]

  var body: some Scene {
    WindowGroup {
      VStack(spacing: 14) {
        Text("made \(count.made)")
        ForEach(names, id: \.self) { n in
          Button(n) {
            lose(n)
            count.made += 1
          }
        }
        Button("Page") {
          _ = ClosedPage()
          count.made += 1
        }
        Button("Pictures") {
          pictures = Pictures()
          count.made += 1
        }
        Button("Hurry") {
          hurry.toggle()
          if hurry { shortThreads() }
          count.made += 1
        }
        Button("Large") {
          makeLarge()
          count.made += 1
        }
        Button("Odd") {
          makeOdd()
          count.made += 1
        }
      }
    }
  }
}
