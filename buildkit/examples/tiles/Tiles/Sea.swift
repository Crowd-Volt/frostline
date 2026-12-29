import MetalKit
import SwiftUI

/// Draws the sea of Shaders.metal into a view, or once into a picture.
final class Sea: NSObject, MTKViewDelegate {
    let device: MTLDevice, queue: MTLCommandQueue, pipeline: MTLRenderPipelineState, sky: MTLTexture?
    let start = Date()

    init?(device: MTLDevice) {
        guard let queue = device.makeCommandQueue(), let library = device.makeDefaultLibrary() else { return nil }
        let shape = MTLRenderPipelineDescriptor()
        shape.vertexFunction = library.makeFunction(name: "sea_corner")
        shape.fragmentFunction = library.makeFunction(name: "sea")
        shape.colorAttachments[0].pixelFormat = .bgra8Unorm
        guard let pipeline = try? device.makeRenderPipelineState(descriptor: shape) else { return nil }
        self.device = device; self.queue = queue; self.pipeline = pipeline
        let picture = MTLTextureDescriptor.texture2DDescriptor(pixelFormat: .rgba8Unorm, width: 8, height: 8, mipmapped: false)
        sky = device.makeTexture(descriptor: picture)
        var bytes: [UInt8] = []
        for place in 0..<64 { bytes += (place / 8 + place % 8) % 4 == 0 ? [255, 255, 255, 255] : [250, UInt8(150 + place), 90, 255] }
        sky?.replace(region: MTLRegionMake2D(0, 0, 8, 8), mipmapLevel: 0, withBytes: bytes, bytesPerRow: 32)
    }

    func draw(into pass: MTLRenderPassDescriptor, size: CGSize, time: Float, commands: MTLCommandBuffer) {
        guard let encoder = commands.makeRenderCommandEncoder(descriptor: pass) else { return }
        var weather = (SIMD2<Float>(Float(size.width), Float(size.height)), time, Float(0.12))
        encoder.setRenderPipelineState(pipeline)
        encoder.setFragmentBytes(&weather, length: MemoryLayout.stride(ofValue: weather), index: 0)
        encoder.setFragmentTexture(sky, index: 0)
        encoder.drawPrimitives(type: .triangle, vertexStart: 0, vertexCount: 3)
        encoder.endEncoding()
    }

    func mtkView(_ view: MTKView, drawableSizeWillChange size: CGSize) {}

    func draw(in view: MTKView) {
        guard let pass = view.currentRenderPassDescriptor, let drawable = view.currentDrawable, let commands = queue.makeCommandBuffer() else { return }
        draw(into: pass, size: view.drawableSize, time: Float(Date().timeIntervalSince(start)), commands: commands)
        commands.present(drawable); commands.commit()
    }

    /// The sea at time 1, SIDE pixels wide and high
    func still(side: Int) -> CGImage? {
        guard let target = Numbers.blank(device, side, .bgra8Unorm), let commands = queue.makeCommandBuffer() else { return nil }
        let pass = MTLRenderPassDescriptor()
        pass.colorAttachments[0].texture = target; pass.colorAttachments[0].loadAction = .clear; pass.colorAttachments[0].storeAction = .store
        draw(into: pass, size: CGSize(width: side, height: side), time: 1, commands: commands)
        commands.commit(); commands.waitUntilCompleted()
        var bytes = [UInt8](repeating: 0, count: side * side * 4)
        target.getBytes(&bytes, bytesPerRow: side * 4, from: MTLRegionMake2D(0, 0, side, side), mipmapLevel: 0)
        guard let data = CGDataProvider(data: Data(bytes) as CFData), let space = CGColorSpace(name: CGColorSpace.sRGB) else { return nil }
        return CGImage(width: side, height: side, bitsPerComponent: 8, bitsPerPixel: 32, bytesPerRow: side * 4, space: space,
                       bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.noneSkipFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue), provider: data, decode: nil, shouldInterpolate: false, intent: .defaultIntent)
    }
}

struct SeaView: UIViewRepresentable {
    func makeCoordinator() -> Sea? { MTLCreateSystemDefaultDevice().flatMap(Sea.init) }

    func makeUIView(context: Context) -> MTKView {
        let view = MTKView(frame: .zero, device: context.coordinator?.device)
        view.colorPixelFormat = .bgra8Unorm; view.preferredFramesPerSecond = 30; view.delegate = context.coordinator
        return view
    }

    func updateUIView(_ view: MTKView, context: Context) {}
}
