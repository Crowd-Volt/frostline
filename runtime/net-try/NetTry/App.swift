import CryptoKit
import Foundation
import Network
import SwiftUI
import WebKit

// An app of our own that asks a server in every way an app can, for runtime/net-try/net_try.py. It knows nothing of Frostline.
// Each line on the screen, and in the log, is: the way, then the status, the answer's length, the SHA-256 of its bytes, and one header.
let base = ProcessInfo.processInfo.environment["NET_TRY_SERVER"] ?? "http://127.0.0.1:17490"
let asks = CommandLine.arguments.contains("--ask")

func sum(_ d: Data) -> String { SHA256.hash(data: d).map { String(format: "%02x", $0) }.joined().prefix(16).description }
func say(_ r: URLResponse?, _ d: Data) -> String {
  let h = r as? HTTPURLResponse
  return "\(h?.statusCode ?? 0) \(d.count) \(sum(d)) \(h?.value(forHTTPHeaderField: "X-Try") ?? "-") \(h?.value(forHTTPHeaderField: "Content-Type") ?? "-")"
}

/// A session's own delegate, as many apps have one: it decides on the answer, collects the bytes and hears the end.
final class Collector: NSObject, URLSessionDataDelegate, URLSessionDownloadDelegate, @unchecked Sendable {
  var data = Data(), response: URLResponse?, done: CheckedContinuation<String, Error>?, body: Data?
  func urlSession(_ s: URLSession, dataTask: URLSessionDataTask, didReceive r: URLResponse, completionHandler h: @escaping (URLSession.ResponseDisposition) -> Void) {
    response = r
    h(.allow)
  }
  func urlSession(_ s: URLSession, dataTask: URLSessionDataTask, didReceive d: Data) { data.append(d) }
  func urlSession(_ s: URLSession, downloadTask t: URLSessionDownloadTask, didFinishDownloadingTo f: URL) {
    data = (try? Data(contentsOf: f)) ?? Data()
    response = t.response
  }
  func urlSession(_ s: URLSession, task: URLSessionTask, needNewBodyStream h: @escaping (InputStream?) -> Void) { h(InputStream(data: body ?? Data())) }
  func urlSession(_ s: URLSession, task: URLSessionTask, didCompleteWithError e: Error?) {
    if let e { done?.resume(throwing: e) } else { done?.resume(returning: say(response, data)) }
    done = nil
  }
}

@MainActor final class Runner: ObservableObject {
  @Published var lines: [String] = []
  @Published var state = "ready"
  let cached: URLSession = {
    let c = URLSessionConfiguration.default
    c.urlCache = URLCache(memoryCapacity: 4 << 20, diskCapacity: 16 << 20)
    return URLSession(configuration: c)
  }()
  var kept: [Any] = []

  func url(_ p: String) -> URL { URL(string: base + p)! }
  func step(_ name: String, _ f: @escaping () async throws -> String) async {
    var line: String
    do { line = "\(name): \(try await f())" } catch {
      let e = error as NSError
      line = "\(name): error \(e.domain) \(e.code) \(e.localizedDescription)"
    }
    lines.append(line)
    NSLog("NET-TRY %@", line)
  }

  func own(_ make: (URLSession, Collector) -> URLSessionTask, body: Data? = nil, _ c: URLSessionConfiguration = .default) async throws -> String {
    let k = Collector()
    k.body = body
    let s = URLSession(configuration: c, delegate: k, delegateQueue: nil)
    return try await withCheckedThrowingContinuation { go in
      k.done = go
      make(s, k).resume()
      s.finishTasksAndInvalidate()
    }
  }

  func all() async {
    state = "running"
    lines = []
    let s = URLSession.shared
    await step("async") { let (d, r) = try await s.data(from: self.url("/async")); return say(r, d) }
    await step("handler") {
      try await withCheckedThrowingContinuation { c in
        s.dataTask(with: self.url("/handler")) { d, r, e in
          if let e { c.resume(throwing: e) } else { c.resume(returning: say(r, d ?? Data())) }
        }.resume()
      }
    }
    await step("delegate") { try await self.own { s, _ in s.dataTask(with: self.url("/delegate")) } }
    await step("ephemeral") { try await self.own({ s, _ in s.dataTask(with: self.url("/ephemeral")) }, .ephemeral) }
    await step("post") {
      var q = URLRequest(url: self.url("/post"))
      q.httpMethod = "POST"
      q.httpBody = Data(#"{"name":"Ada","password":"made-up-one"}"#.utf8)
      q.setValue("application/json", forHTTPHeaderField: "Content-Type")
      q.setValue("Bearer made-up-token", forHTTPHeaderField: "Authorization")
      let (d, r) = try await s.data(for: q)
      return say(r, d)
    }
    await step("upload") {
      var q = URLRequest(url: self.url("/upload"))
      q.httpMethod = "PUT"
      let (d, r) = try await s.upload(for: q, from: Data(repeating: 65, count: 40000))
      return say(r, d)
    }
    await step("upload-file") {
      let f = FileManager.default.temporaryDirectory.appendingPathComponent("up.bin")
      try Data(repeating: 66, count: 90000).write(to: f)
      var q = URLRequest(url: self.url("/upload-file"))
      q.httpMethod = "POST"
      let (d, r) = try await s.upload(for: q, fromFile: f)
      return say(r, d)
    }
    await step("upload-stream") {
      var q = URLRequest(url: self.url("/upload-stream"))
      q.httpMethod = "POST"
      let body = Data(repeating: 67, count: 50000), request = q
      return try await self.own({ s, _ in s.uploadTask(withStreamedRequest: request) }, body: body)
    }
    await step("download") {
      let (f, r) = try await s.download(from: self.url("/download"))
      return say(r, try Data(contentsOf: f))
    }
    await step("download-delegate") { try await self.own { s, _ in s.downloadTask(with: self.url("/download-delegate")) } }
    await step("bytes") {
      let (b, r) = try await s.bytes(from: self.url("/bytes"))
      var d = Data()
      for try await x in b { d.append(x) }
      return say(r, d)
    }
    await step("lines") {
      let (b, r) = try await s.bytes(from: self.url("/lines"))
      var d = Data()
      for try await l in b.lines { d.append(Data((l + "\n").utf8)) }
      return say(r, d)
    }
    await step("cached") { let (d, r) = try await self.cached.data(from: self.url("/cached")); return say(r, d) }
    await step("cached-only") {
      var q = URLRequest(url: self.url("/cached"))
      q.cachePolicy = .returnCacheDataDontLoad
      let (d, r) = try await self.cached.data(for: q)
      return say(r, d)
    }
    await step("combine") {
      try await withCheckedThrowingContinuation { c in
        self.kept.append(s.dataTaskPublisher(for: self.url("/combine")).sink(
          receiveCompletion: { if case .failure(let e) = $0 { c.resume(throwing: e) } }, receiveValue: { c.resume(returning: say($0.response, $0.data)) }))
      }
    }
    await step("contents-of") { let u = self.url("/contents-of"); let d = try await Task.detached { try Data(contentsOf: u) }.value; return "- \(d.count) \(sum(d))" }
    await step("two") {
      async let a = s.data(from: self.url("/two?a")), b = s.data(from: self.url("/two?b"))
      let (x, y) = try await (a, b)
      return say(x.1, x.0) + " " + say(y.1, y.0)
    }
    await step("redirected") { let (d, r) = try await s.data(from: self.url("/redirect?to=/redirected")); return say(r, d) + " " + (r.url?.path ?? "") }
    state = "done \(lines.count)"
    NSLog("NET-TRY done %d", lines.count)
  }

  func one(_ path: String) async {
    state = "running"
    let a = Date()
    await step("one") { let (d, r) = try await URLSession.shared.data(from: self.url(path)); return say(r, d) }
    state = String(format: "one in %.0f ms", Date().timeIntervalSince(a) * 1000)
    NSLog("NET-TRY %@", state)
  }

  func many() async {
    state = "running"
    let c = URLSessionConfiguration.ephemeral
    c.urlCache = nil
    let s = URLSession(configuration: c), a = Date()
    for i in 0..<200 { _ = try? await s.data(from: url("/many?size=2000&i=\(i)")) }
    state = String(format: "200 in %.1f ms", Date().timeIntervalSince(a) * 1000)
    NSLog("NET-TRY %@", state)
  }

  /// what no recorder inside URLSession sees
  func besides() async {
    state = "running"
    let u = URL(string: base)!, next = NWEndpoint.Port(rawValue: UInt16(u.port! + 1))!  // the server's second port: a connection to an address no call used
    let n = NWConnection(host: NWEndpoint.Host(u.host!), port: next, using: .tcp)
    n.start(queue: .main)
    n.send(content: Data("GET /raw HTTP/1.1\r\nHost: x\r\n\r\n".utf8), completion: .contentProcessed { _ in })
    kept.append(n)
    var w = URLComponents(string: base)!
    w.scheme = "ws"
    w.path = "/socket"
    let ws = URLSession.shared.webSocketTask(with: w.url!)
    ws.resume()
    ws.receive { _ in }
    kept.append(ws)
    let b = URLSession(configuration: .background(withIdentifier: "dev.frostline.nettry.background"))
    let t = b.downloadTask(with: url("/background"))
    t.resume()
    kept.append(contentsOf: [b, t])
    web = true
    try? await Task.sleep(nanoseconds: 1_500_000_000)
    state = "besides"
    NSLog("NET-TRY besides")
  }
  @Published var web = false
}

struct Web: UIViewRepresentable {
  func makeUIView(context: Context) -> WKWebView { WKWebView() }
  func updateUIView(_ v: WKWebView, context: Context) { v.load(URLRequest(url: URL(string: base + "/web")!)) }
}

@main struct NetTryApp: App {
  @StateObject var r = Runner()
  var body: some Scene {
    WindowGroup {
      VStack(alignment: .leading, spacing: 6) {
        Text(r.state).font(.headline)
        HStack {
          Button("Run all") { Task { await r.all() } }
          Button("Run 200") { Task { await r.many() } }
          Button("One") { Task { await r.one("/one") } }
          Button("Besides") { Task { await r.besides() } }
        }
        if r.web { Web().frame(height: 60) }
        ScrollView { ForEach(r.lines, id: \.self) { Text($0).font(.caption2.monospaced()).frame(maxWidth: .infinity, alignment: .leading) } }
        Spacer()
      }.padding()
        .task { if asks { await r.all() } }
    }
  }
}
