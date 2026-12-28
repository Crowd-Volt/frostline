import CoreGraphics
import CoreImage
import CoreML
import Lenses
import Metal
import SceneKit
import Shades
import SwiftUI

/// Everything of this app that has a value which can be compared: the kernels of Numbers.metal and of the package, the picture
/// that the sea draws, SwiftUI's effects, Core Image's kernels, the two models and the scene. `Documents/numbers.json` holds it.
@MainActor
enum Numbers {
    static let rows = 16

    static func inputs() -> ([SIMD4<Float>], [SIMD4<Float>]) {
        var a = [SIMD4<Float>](repeating: .zero, count: rows), b = a
        for place in 0..<rows * 4 {
            a[place / 4][place % 4] = (Float(place) - 31.5) * 0.217 + 0.013 * Float(place % 4)
            b[place / 4][place % 4] = 0.031 + Float(place * 7 % 64) * 0.173
        }
        return (a, b)
    }

    static func hex(_ words: UnsafeBufferPointer<UInt32>) -> String {
        words.map { word in let text = String(word, radix: 16); return String(repeating: "0", count: 8 - text.count) + text }.joined()
    }

    static func kernels(_ library: MTLLibrary, _ device: MTLDevice) throws -> [String: String] {
        guard let queue = device.makeCommandQueue() else { return [:] }
        let (a, b) = inputs(), size = rows * 16
        var table: [String: String] = [:]
        for name in library.functionNames.sorted() where name.hasPrefix("n_") {
            let constants = MTLFunctionConstantValues()
            var louder = true, gain = Float(2.5), steps = Int32(3)
            constants.setConstantValue(&louder, type: .bool, index: 0); constants.setConstantValue(&gain, type: .float, index: 1); constants.setConstantValue(&steps, type: .int, index: 2)
            do {
                let function = try library.makeFunction(name: name, constantValues: constants)
                let pipeline = try device.makeComputePipelineState(function: function)
                guard let commands = queue.makeCommandBuffer(), let encoder = commands.makeComputeCommandEncoder(),
                      let first = device.makeBuffer(bytes: a, length: size), let second = device.makeBuffer(bytes: b, length: size), let out = device.makeBuffer(length: size) else { continue }
                memset(out.contents(), 0, size)
                encoder.setComputePipelineState(pipeline)
                encoder.setBuffer(first, offset: 0, index: 0); encoder.setBuffer(second, offset: 0, index: 1); encoder.setBuffer(out, offset: 0, index: 2)
                if name == "n_group" { encoder.setThreadgroupMemoryLength(64, index: 0) }
                if name == "n_texture" { encoder.setTexture(ramp(device), index: 0); encoder.setTexture(blank(device, 4, .rgba16Float), index: 1) }
                encoder.dispatchThreadgroups(MTLSize(width: rows / 4, height: 1, depth: 1), threadsPerThreadgroup: MTLSize(width: 4, height: 1, depth: 1))
                encoder.endEncoding(); commands.commit(); commands.waitUntilCompleted()
                if let error = commands.error { throw error }
                table[name] = hex(UnsafeBufferPointer(start: out.contents().assumingMemoryBound(to: UInt32.self), count: rows * 4))
            } catch {
                table[name] = "error: \(error.localizedDescription)"
            }
        }
        return table
    }

    nonisolated static func blank(_ device: MTLDevice, _ side: Int, _ format: MTLPixelFormat) -> MTLTexture? {
        let shape = MTLTextureDescriptor.texture2DDescriptor(pixelFormat: format, width: side, height: side, mipmapped: false)
        shape.usage = [.shaderRead, .shaderWrite, .renderTarget]
        return device.makeTexture(descriptor: shape)
    }

    static func ramp(_ device: MTLDevice) -> MTLTexture? {
        let shape = MTLTextureDescriptor.texture2DDescriptor(pixelFormat: .rgba8Unorm, width: 4, height: 4, mipmapped: false)
        let texture = device.makeTexture(descriptor: shape)
        var bytes: [UInt8] = []
        for place in 0..<16 { bytes += [UInt8(place * 16), UInt8(255 - place * 9), UInt8(place * place), UInt8(128 + place)] }
        texture?.replace(region: MTLRegionMake2D(0, 0, 4, 4), mipmapLevel: 0, withBytes: bytes, bytesPerRow: 16)
        return texture
    }

    /// The colours of IMAGE at 8 times 8 places
    static func colours(_ image: CGImage?) -> String {
        guard let image, let space = CGColorSpace(name: CGColorSpace.sRGB) else { return "error: no picture" }
        var pixels = [UInt8](repeating: 0, count: image.width * image.height * 4)
        guard let context = CGContext(data: &pixels, width: image.width, height: image.height, bitsPerComponent: 8, bytesPerRow: image.width * 4, space: space, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return "error: no context" }
        context.draw(image, in: CGRect(x: 0, y: 0, width: image.width, height: image.height))
        var words: [String] = []
        for place in 0..<64 {
            let row = (place / 8 * 2 + 1) * image.height / 16, column = (place % 8 * 2 + 1) * image.width / 16
            let at = (row * image.width + column) * 4
            words.append(pixels[at..<at + 4].map { ($0 < 16 ? "0" : "") + String($0, radix: 16) }.joined())
        }
        return words.joined(separator: " ")
    }

    /// A picture of our own for the effect that takes one
    static var leaf: Image {
        let size = CGSize(width: 8, height: 8), format = UIGraphicsImageRendererFormat()
        format.scale = 1; format.opaque = true
        return Image(uiImage: UIGraphicsImageRenderer(size: size, format: format).image { context in
            UIColor(red: 0, green: 0.5, blue: 0.25, alpha: 1).setFill(); context.fill(CGRect(origin: .zero, size: size))
            UIColor(red: 1, green: 1, blue: 0, alpha: 1).setFill(); context.fill(CGRect(x: 0, y: 0, width: 4, height: 4))
        })
    }

    static func effect(_ view: some View) -> String {
        let renderer = ImageRenderer(content: view.frame(width: 64, height: 64))
        renderer.scale = 1
        return colours(renderer.cgImage)
    }

    static func picture() -> CIImage {
        let strips: [(CIColor, CGRect)] = [(CIColor(red: 0.8, green: 0.2, blue: 0.4), CGRect(x: 0, y: 0, width: 20, height: 64)), (CIColor(red: 0.1, green: 0.6, blue: 0.9), CGRect(x: 20, y: 0, width: 44, height: 64))]
        return strips.reduce(CIImage(color: CIColor(red: 0, green: 0, blue: 0)).cropped(to: CGRect(x: 0, y: 0, width: 64, height: 64))) { CIImage(color: $1.0).cropped(to: $1.1).composited(over: $0) }
    }

    static func lens(_ make: () throws -> CIImage?) -> String {
        do {
            guard let image = try make() else { return "error: no picture" }
            return colours(CIContext().createCGImage(image, from: CGRect(x: 0, y: 0, width: 64, height: 64)))
        } catch { return "error: \(error.localizedDescription)" }
    }

    // Two classes that the build makes from the models. "Cannot find 'Tripler' in scope": run `python3 make-files.py` first, it writes them
    static func tripled(_ x: Double) -> String {
        do { return String(try Tripler(configuration: MLModelConfiguration()).prediction(x: x).y) } catch { return "error: \(error.localizedDescription)" }
    }

    static func halved(_ x: Double) -> String {
        do { return String(try Halver(configuration: MLModelConfiguration()).prediction(x: x).y) } catch { return "error: \(error.localizedDescription)" }
    }

    static func scene() -> String {
        guard let scene = SCNScene(named: "art.scnassets/house.dae") else { return "error: no scene" }
        var lines: [String] = []
        scene.rootNode.enumerateChildNodes { node, _ in
            let place = node.simdWorldPosition, box = node.boundingBox
            let colour = (node.geometry?.firstMaterial?.diffuse.contents as? UIColor).map { "\($0.cgColor.components ?? [])" } ?? "-"
            lines.append("\(node.name ?? "-") \(place.x) \(place.y) \(place.z) \(box.min.x) \(box.max.y) \(node.geometry?.elements.map(\.primitiveCount) ?? []) \(colour) \(node.animationKeys)")
        }
        return lines.sorted().joined(separator: "\n")
    }

    static func all() -> [String: [String: String]] {
        var out: [String: [String: String]] = [:]
        if let device = MTLCreateSystemDefaultDevice(), let library = device.makeDefaultLibrary() {
            out["kernels"] = (try? kernels(library, device)) ?? [:]
            out["sea"] = ["sea": Sea(device: device).map { colours($0.still(side: 64)) } ?? "error: no sea"]
        }
        if let device = MTLCreateSystemDefaultDevice(), let library = Shades.library(device) { out["package"] = (try? kernels(library, device)) ?? [:] }
        let stripes = LinearGradient(colors: [.red, .green, .blue], startPoint: .topLeading, endPoint: .bottomTrailing)
        out["effects"] = ["none": effect(stripes), "tint": effect(stripes.colorEffect(ShaderLibrary.tint(.color(.orange), .float(0.5)))), "checks": effect(stripes.colorEffect(ShaderLibrary.checks(.float(16)))),
                          "wave": effect(stripes.distortionEffect(ShaderLibrary.wave(.float(8), .float(6)), maxSampleOffset: CGSize(width: 0, height: 6))),
                          "stamp": effect(stripes.colorEffect(ShaderLibrary.stamp(.boundingRect, .image(leaf), .floatArray([0.2, 0.8, 0.5])))),
                          "smear": effect(stripes.layerEffect(ShaderLibrary.smear(.float(9)), maxSampleOffset: CGSize(width: 9, height: 0)))]
        let plain = picture()
        out["lenses"] = ["none": lens { plain }, "warm": lens { try Lenses.warm(plain, by: 0.25) }, "pairs": lens { try Lenses.pairs(plain, distance: 8) }, "lean": lens { try Lenses.lean(plain, by: 0.5) }]
        out["models"] = ["Tripler 14": tripled(14), "Halver 7": halved(7)]
        out["scene"] = ["house.dae": scene()]
        return out
    }

    static func write() -> Int {
        let table = all()
        if let folder = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first, let data = try? JSONSerialization.data(withJSONObject: table, options: [.sortedKeys, .prettyPrinted]) {
            try? data.write(to: folder.appendingPathComponent("numbers.json"))
        }
        return table["kernels"]?.values.filter { !$0.hasPrefix("error") }.count ?? 0
    }
}
