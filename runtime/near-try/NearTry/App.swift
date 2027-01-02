import Foundation
import Network
import SwiftUI
import dnssd

// What an app finds of the services around it, by Apple's Network framework. near_try.py reads the six lines.
@MainActor final class Near: ObservableObject {
  @Published var said = ["own": "-", "connected": "-", "another": "-", "gone": "-", "nobody": "-", "name": "-"]
  private let name = UUID().uuidString
  private var listener: NWListener?
  private var browsers: [NWBrowser] = []
  private var connection: NWConnection?
  private var plain: DNSServiceRef?

  // An app asks in this way whether the local network is allowed: it offers a service of its own and waits until it finds it. Expo Go for SDK 55 does
  // before it opens a project
  func start() {
    listener = try? NWListener(using: .tcp)
    listener?.service = NWListener.Service(name: name, type: "_preflight_check._tcp")
    listener?.newConnectionHandler = { one in
      one.start(queue: .main)
      one.send(content: Data("hello".utf8), isComplete: true, completion: .idempotent)
    }
    listener?.start(queue: .main)
    look("own", "_preflight_check._tcp", peer: true) { [self] found in
      guard connection == nil, let own = found.first(where: { "\($0.endpoint)".contains(name) }) else { return }
      said["own"] = "found"
      connection = NWConnection(to: own.endpoint, using: .tcp)
      let began = ContinuousClock.now
      connection?.receive(minimumIncompleteLength: 5, maximumLength: 5) { data, _, _, error in
        MainActor.assumeIsolated { self.said["connected"] = data.map { String(decoding: $0, as: UTF8.self) + " after \(ms(began)) ms" } ?? "\(error.debugDescription)" }
      }
      connection?.start(queue: .main)
    }
    // the same for an app that only looks: a service that the older interface offers, and is taken back two seconds after it was found; and nobody's
    DNSServiceRegister(&plain, 0, 0, "another", "_frostnear._tcp", nil, nil, UInt16(9999).bigEndian, 0, nil, { _, _, _, _, _, _, _ in }, nil)
    if let plain { DNSServiceSetDispatchQueue(plain, .main) }
    look("another", "_frostnear._tcp", peer: false) { [self] found in
      if found.contains(where: { "\($0.endpoint)".contains("another") }) {
        guard said["another"] == "-" else { return }
        said["another"] = "found"
        DispatchQueue.main.asyncAfter(deadline: .now() + 2) { MainActor.assumeIsolated { DNSServiceRefDeallocate(self.plain) } }
      } else if said["another"] == "found" {
        said["gone"] = "heard"
      }
    }
    // what a program without that framework does: the name that the services are at, asked for with the C library
    Task.detached {
      var host = [CChar](repeating: 0, count: 256)
      gethostname(&host, 255)
      let name = String(cString: host).prefix { $0 != "." }.appending(".local"), began = ContinuousClock.now
      var hints = addrinfo(), first: UnsafeMutablePointer<addrinfo>?
      hints.ai_socktype = SOCK_STREAM
      let wrong = getaddrinfo(name, "80", &hints, &first)
      var many = 0
      while let one = first { (many, first) = (many + 1, one.pointee.ai_next) }
      let word = wrong == 0 ? "\(many) addresses after \(ms(began)) ms" : "\(String(cString: gai_strerror(wrong))) after \(ms(began)) ms"
      await MainActor.run { self.said["name"] = word }
    }
    look("nobody", "_frostnobody._tcp", peer: false) { [self] found in said["nobody"] = "found \(found.count)" }
  }

  private func look(_ what: String, _ type: String, peer: Bool, _ found: @escaping @MainActor (Set<NWBrowser.Result>) -> Void) {
    let how = NWParameters()
    how.includePeerToPeer = peer
    let browser = NWBrowser(for: .bonjour(type: type, domain: nil), using: how)
    browser.browseResultsChangedHandler = { results, _ in MainActor.assumeIsolated { found(results) } }
    browser.stateUpdateHandler = { state in
      MainActor.assumeIsolated { if what == "nobody" || state != .ready { self.said[what] = "\(state)" } }
    }
    browser.start(queue: .main)
    browsers.append(browser)
  }
}

func ms(_ began: ContinuousClock.Instant) -> Int { Int((ContinuousClock.now - began) / .milliseconds(1)) }

@main struct NearTry: App {
  @StateObject private var near = Near()
  var body: some Scene {
    WindowGroup {
      VStack(alignment: .leading, spacing: 14) { ForEach(near.said.keys.sorted(), id: \.self) { Text("\($0): \(near.said[$0] ?? "")") } }
        .onAppear { near.start() }
    }
  }
}
