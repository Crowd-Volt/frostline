import AVFoundation
import SwiftUI

// Reads the middle of the upper and of the lower half of every frame the camera gives, and tells the colours in the order they came, each with the
// time it stayed: the first nine since the camera was opened, and the last three.
final class Eye: NSObject, ObservableObject, AVCaptureVideoDataOutputSampleBufferDelegate {
  @Published var first = ""
  @Published var seen = "nothing"
  @Published var frames = 0
  @Published var size = ""
  let session = AVCaptureSession()
  private let queue = DispatchQueue(label: "eye")
  private var runs: [(String, Double)] = []
  private var count = 0
  private var last = 0.0

  func open() {
    guard session.inputs.isEmpty else { return session.startRunning() }
    AVCaptureDevice.requestAccess(for: .video) { [self] allowed in
      guard allowed, let camera = AVCaptureDevice.default(for: .video), let input = try? AVCaptureDeviceInput(device: camera) else {
        DispatchQueue.main.async { self.seen = allowed ? "no camera" : "not allowed" }
        return
      }
      let output = AVCaptureVideoDataOutput()
      output.videoSettings = [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA]
      output.setSampleBufferDelegate(self, queue: queue)
      session.beginConfiguration()
      session.sessionPreset = .vga640x480
      session.addInput(input)
      session.addOutput(output)
      output.connection(with: .video)?.videoOrientation = .portrait
      session.commitConfiguration()
      queue.async { self.runs = []; self.count = 0 }
      session.startRunning()
    }
  }
  func close() { session.stopRunning() }

  func captureOutput(_ output: AVCaptureOutput, didOutput sample: CMSampleBuffer, from connection: AVCaptureConnection) {
    guard let picture = CMSampleBufferGetImageBuffer(sample) else { return }
    CVPixelBufferLockBaseAddress(picture, .readOnly)
    let w = CVPixelBufferGetWidth(picture), h = CVPixelBufferGetHeight(picture), row = CVPixelBufferGetBytesPerRow(picture)
    let base = CVPixelBufferGetBaseAddress(picture)!.assumingMemoryBound(to: UInt8.self)
    func name(_ y: Int) -> String {
      let p = base + y * row + w / 2 * 4
      let (b, g, r) = (p[0] > 127, p[1] > 127, p[2] > 127)
      if r && g && b { return "white" }
      return r ? (g ? "yellow" : "red") : g ? "green" : b ? "blue" : "black"
    }
    let up = name(h / 4), down = name(h * 3 / 4)
    CVPixelBufferUnlockBaseAddress(picture, .readOnly)
    let colour = up == down ? up : up + "/" + down
    let now = CMTimeGetSeconds(CMSampleBufferGetPresentationTimeStamp(sample))
    count += 1
    if !runs.isEmpty { runs[runs.count - 1].1 += now - last }  // the last frame stayed until this one came
    if runs.last?.0 != colour { runs.append((colour, 0)) }
    if runs.count > 200 { runs.removeSubrange(9..<100) }
    last = now
    guard count % 15 == 0 else { return }
    func told(_ some: ArraySlice<(String, Double)>) -> String { some.map { "\($0.0) \(Int($0.1 * 1000))" }.joined(separator: ", ") }
    let first = told(runs.prefix(9)), last = told(runs.suffix(3)), n = count
    DispatchQueue.main.async { self.first = first; self.seen = last; self.frames = n; self.size = "\(w)x\(h)" }
  }
}

struct Preview: UIViewRepresentable {
  let session: AVCaptureSession
  final class Box: UIView {
    override class var layerClass: AnyClass { AVCaptureVideoPreviewLayer.self }
  }
  func makeUIView(context: Context) -> Box {
    let box = Box()
    (box.layer as? AVCaptureVideoPreviewLayer)?.session = session
    return box
  }
  func updateUIView(_ box: Box, context: Context) {}
}

@main struct CameraTry: App {
  @StateObject private var eye = Eye()
  @State private var kept = CameraTry.files()
  /// The videos that lie in this app's tmp for the camera.
  static func files() -> Int { ((try? FileManager.default.contentsOfDirectory(atPath: NSTemporaryDirectory())) ?? []).filter { $0.hasPrefix("frostline-camera-") }.count }
  var body: some Scene {
    WindowGroup {
      VStack(spacing: 10) {
        Text("first " + eye.first).font(.footnote).accessibilityIdentifier("first")
        Text("seen " + eye.seen).font(.footnote).accessibilityIdentifier("seen")
        Text("frames \(eye.frames) of \(eye.size)").accessibilityIdentifier("frames")
        HStack { Button("Open") { eye.open() }; Button("Close") { eye.close() }; Button("Count") { kept = CameraTry.files() } }
        Text("kept \(kept)").accessibilityIdentifier("kept")
        Preview(session: eye.session).frame(width: 270, height: 360)
      }.padding()
    }
  }
}
