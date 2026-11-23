// Wave3Rendering.swift (ParityLab Wave 3 P0): image-symbol-font-fidelity, scroll-indicator-refresh,
// metal-capabilities, engine-sdk-smoke. Only system frameworks: no third-party SDK or engine download is needed.
import ImageIO
import JavaScriptCore
import Metal
import SwiftUI
import UIKit
import UniformTypeIdentifiers
import WebKit

// ------------------------------------------------------------------------------------------ image-symbol-font-fidelity
enum FidelityProbe {
    /// 16x16 image, four 8x8 quadrants: red, green (top), blue, yellow (bottom).
    static let quadrantColors: [[Int]] = [[255, 0, 0], [0, 255, 0], [0, 0, 255], [255, 255, 0]]
    static let samplePoints: [(Int, Int)] = [(4, 4), (12, 4), (4, 12), (12, 12)]
    /// 16x16 lossless WebP of the same four quadrants.
    static let webpBase64 = "UklGRjYAAABXRUJQVlA4TCoAAAAvD8ADAB8gEEjaH3qN+RcQFPk/2vwHXySAMNtokpOc5L3PIKL/sekH9QE="

    static func makeQuadrantImage(space: CGColorSpace = CGColorSpace(name: CGColorSpace.sRGB)!) -> CGImage? {
        guard let context = CGContext(
            data: nil, width: 16, height: 16, bitsPerComponent: 8, bytesPerRow: 0, space: space,
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
        ) else { return nil }
        let rects = [CGRect(x: 0, y: 8, width: 8, height: 8), CGRect(x: 8, y: 8, width: 8, height: 8),
                     CGRect(x: 0, y: 0, width: 8, height: 8), CGRect(x: 8, y: 0, width: 8, height: 8)]
        for (index, rect) in rects.enumerated() {
            let c = quadrantColors[index]
            // The fill colour must carry the context's own colour space, or it is read as device RGB and converted.
            let colour = CGColor(colorSpace: space, components: [CGFloat(c[0]) / 255, CGFloat(c[1]) / 255, CGFloat(c[2]) / 255, 1])
            context.setFillColor(colour ?? CGColor(red: 0, green: 0, blue: 0, alpha: 1))
            context.fill(rect)
        }
        return context.makeImage()
    }

    static func encode(_ image: CGImage, type: UTType, quality: Double? = nil) -> Data? {
        let data = NSMutableData()
        guard let destination = CGImageDestinationCreateWithData(data, type.identifier as CFString, 1, nil) else { return nil }
        var options: [CFString: Any] = [:]
        if let quality = quality { options[kCGImageDestinationLossyCompressionQuality] = quality }
        CGImageDestinationAddImage(destination, image, options as CFDictionary)
        return CGImageDestinationFinalize(destination) ? data as Data : nil
    }

    static func decode(_ data: Data) -> CGImage? {
        guard let source = CGImageSourceCreateWithData(data as CFData, nil) else { return nil }
        return CGImageSourceCreateImageAtIndex(source, 0, nil)
    }

    /// RGBA8 bytes of `image` drawn into an sRGB (or given) context.
    static func rgba(_ image: CGImage, space: CGColorSpace = CGColorSpace(name: CGColorSpace.sRGB)!) -> [UInt8] {
        var bytes = [UInt8](repeating: 0, count: image.width * image.height * 4)
        bytes.withUnsafeMutableBytes { buffer in
            if let context = CGContext(
                data: buffer.baseAddress, width: image.width, height: image.height, bitsPerComponent: 8,
                bytesPerRow: image.width * 4, space: space, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
            ) {
                context.draw(image, in: CGRect(x: 0, y: 0, width: image.width, height: image.height))
            }
        }
        return bytes
    }

    /// Samples the four quadrant centres and returns (flat samples, max deviation from the expected colours).
    static func quadrantSamples(_ image: CGImage, space: CGColorSpace = CGColorSpace(name: CGColorSpace.sRGB)!) -> ([Int], Int) {
        let bytes = rgba(image, space: space)
        var flat: [Int] = []
        var worst = 0
        for (index, point) in samplePoints.enumerated() {
            let offset = (point.1 * image.width + point.0) * 4
            guard offset + 2 < bytes.count else { return ([], 255) }
            let got = [Int(bytes[offset]), Int(bytes[offset + 1]), Int(bytes[offset + 2])]
            flat.append(contentsOf: got)
            for channel in 0..<3 { worst = max(worst, abs(got[channel] - quadrantColors[index][channel])) }
        }
        return (flat, worst)
    }

    /// Renders a symbol into 64x64 at scale 1 and returns coverage, a 16x16 alpha-mask hash and the dominant opaque colour.
    static func symbolStats(_ image: UIImage?) -> (coverage: Double, hash: String, rgb: [Int]) {
        guard let image = image else { return (0, "none", []) }
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        format.opaque = false
        let renderer = UIGraphicsImageRenderer(size: CGSize(width: 64, height: 64), format: format)
        let rendered = renderer.image { _ in
            let fit = min(56 / max(image.size.width, 1), 56 / max(image.size.height, 1))
            let size = CGSize(width: image.size.width * fit, height: image.size.height * fit)
            image.draw(in: CGRect(x: (64 - size.width) / 2, y: (64 - size.height) / 2, width: size.width, height: size.height))
        }
        guard let cg = rendered.cgImage else { return (0, "none", []) }
        let bytes = rgba(cg)
        var covered = 0
        var hash: UInt64 = 0xcbf2_9ce4_8422_2325
        var red = 0, green = 0, blue = 0, counted = 0
        for cellY in 0..<16 {
            for cellX in 0..<16 {
                var alphaSum = 0
                for y in 0..<4 {
                    for x in 0..<4 {
                        let offset = ((cellY * 4 + y) * 64 + cellX * 4 + x) * 4
                        let alpha = Int(bytes[offset + 3])
                        alphaSum += alpha
                        if alpha > 0 { covered += 1 }
                        if alpha == 255 { red += Int(bytes[offset]); green += Int(bytes[offset + 1]); blue += Int(bytes[offset + 2]); counted += 1 }
                    }
                }
                let quantized = UInt64(alphaSum / 16 / 32)
                hash = (hash ^ quantized) &* 0x100_0000_01b3
            }
        }
        let rgb = counted > 0 ? [red / counted, green / counted, blue / counted] : []
        return ((Double(covered) / 4096 * 10_000).rounded() / 10_000, String(hash, radix: 16), rgb)
    }

    static func run() -> [String: Any] {
        var f: [String: Any] = ["run": 1]
        guard let source = makeQuadrantImage() else { return ["error": "context_failed"] }
        if let png = encode(source, type: .png), let decoded = decode(png) {
            let (samples, worst) = quadrantSamples(decoded)
            f["png_dims"] = [decoded.width, decoded.height]
            f["png_samples"] = samples
            f["png_max_dev"] = worst
            f["png_bytes_nonzero"] = png.count > 0
        } else { f["png_dims"] = []; f["png_max_dev"] = 255 }
        if let jpeg = encode(source, type: .jpeg, quality: 1.0), let decoded = decode(jpeg) {
            let (samples, worst) = quadrantSamples(decoded)
            f["jpeg_dims"] = [decoded.width, decoded.height]
            f["jpeg_samples"] = samples
            f["jpeg_max_dev"] = worst
        } else { f["jpeg_dims"] = []; f["jpeg_max_dev"] = 255 }
        if let heic = encode(source, type: .heic, quality: 1.0), let decoded = decode(heic) {
            let (samples, worst) = quadrantSamples(decoded)
            f["heic_encode_ok"] = true
            f["heic_dims"] = [decoded.width, decoded.height]
            f["heic_samples"] = samples
            f["heic_max_dev"] = worst
        } else { f["heic_encode_ok"] = false; f["heic_max_dev"] = -1 }
        if let data = Data(base64Encoded: webpBase64), let decoded = decode(data) {
            let (samples, worst) = quadrantSamples(decoded)
            f["webp_decode_ok"] = true
            f["webp_dims"] = [decoded.width, decoded.height]
            f["webp_samples"] = samples
            f["webp_max_dev"] = worst
        } else { f["webp_decode_ok"] = false; f["webp_max_dev"] = 255 }
        if let p3 = CGColorSpace(name: CGColorSpace.displayP3), let image = makeQuadrantImage(space: p3),
           let png = encode(image, type: .png), let decoded = decode(png) {
            let (samples, worst) = quadrantSamples(decoded, space: p3)
            f["p3_decoded_space"] = (decoded.colorSpace?.name as String?) ?? "none"
            f["p3_samples"] = samples
            f["p3_max_dev"] = worst
        } else { f["p3_decoded_space"] = "none"; f["p3_max_dev"] = 255 }

        // Template tint: the image alpha is a mask and the tint colour fills it.
        let tint = UIColor(red: 51 / 255, green: 102 / 255, blue: 204 / 255, alpha: 1)
        let view = UIImageView(frame: CGRect(x: 0, y: 0, width: 16, height: 16))
        view.image = UIImage(cgImage: source).withRenderingMode(.alwaysTemplate)
        view.tintColor = tint
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        let tinted = UIGraphicsImageRenderer(size: CGSize(width: 16, height: 16), format: format).image { context in
            view.layer.render(in: context.cgContext)
        }
        if let cg = tinted.cgImage {
            let bytes = rgba(cg)
            let offset = (8 * 16 + 8) * 4
            let got = [Int(bytes[offset]), Int(bytes[offset + 1]), Int(bytes[offset + 2])]
            f["template_tint_rgb"] = got
            f["template_tint_dev"] = zip(got, [51, 102, 204]).map { abs($0 - $1) }.max() ?? 255
        } else { f["template_tint_dev"] = 255 }

        // SF Symbols: monochrome with tint, hierarchical, palette, variable colour.
        let config = UIImage.SymbolConfiguration(pointSize: 40, weight: .regular)
        let symbols: [(String, UIImage?)] = [
            ("mono", UIImage(systemName: "heart.fill", withConfiguration: config)?.withTintColor(.red, renderingMode: .alwaysOriginal)),
            ("hier", UIImage(systemName: "square.stack.3d.up.fill", withConfiguration: config.applying(UIImage.SymbolConfiguration(hierarchicalColor: .blue)))),
            ("palette", UIImage(systemName: "person.crop.circle.badge.plus", withConfiguration: config.applying(UIImage.SymbolConfiguration(paletteColors: [.red, .green, .blue])))),
            ("variable", UIImage(systemName: "wifi", variableValue: 0.5, configuration: config.applying(UIImage.SymbolConfiguration(hierarchicalColor: .black)))),
        ]
        var rendered = 0
        for (name, image) in symbols {
            let stats = symbolStats(image)
            if stats.coverage > 0 { rendered += 1 }
            f["symbol_\(name)_coverage"] = stats.coverage
            f["symbol_\(name)_mask_hash"] = stats.hash
            f["symbol_\(name)_rgb"] = stats.rgb
        }
        f["symbols_rendered"] = rendered

        // Fonts: PostScript names an app commonly names, resolved through UIFont.
        let names = ["Helvetica", "Menlo-Regular", "Georgia", "Courier", "TimesNewRomanPSMT", "AvenirNext-Regular"]
        let resolved = names.map { name -> String in UIFont(name: name, size: 17)?.fontName ?? "missing" }
        f["font_postscript_name_resolved"] = zip(names, resolved).map { $0 == $1 ? $0 : "\($0)=>\($1)" }.joined(separator: ",")
        f["fonts_resolved"] = zip(names, resolved).filter { $0 == $1 }.count
        f["system_font_name"] = UIFont.systemFont(ofSize: 17).fontName
        f["body_font_name"] = UIFont.preferredFont(forTextStyle: .body).fontName
        f["custom_font_registration"] = "not_bundled"
        return f
    }
}

struct FidelityScreen: View {
    @StateObject private var store = ParityReceiptStore()

    var body: some View {
        ParityReceiptScaffold(receiptID: "parity.fidelity.receipt", store: store) {
            VStack(spacing: 14) {
                Button("Run decode and render checks") { store.reset(FidelityProbe.run()) }
                    .buttonStyle(.borderedProminent)
                    .accessibilityIdentifier("parity.fidelity.run")
                Spacer()
            }
            .padding(20)
        }
        .onAppear { store.reset(["run": 0]) }
    }
}

// ----------------------------------------------------------------------------------------------- scroll-indicator-refresh
final class ScrollTableViewController: ParityProbeVC, UITableViewDataSource, UITableViewDelegate {
    private let table = UITableView()
    private let refresh = UIRefreshControl()
    private var refreshCalls = 0
    private var scrollsToTop = 0

    override func viewDidLoad() {
        super.viewDidLoad()
        table.dataSource = self
        table.delegate = self
        table.rowHeight = 44
        table.contentInsetAdjustmentBehavior = .never
        table.accessibilityIdentifier = "parity.scrollind.table"
        table.register(UITableViewCell.self, forCellReuseIdentifier: "cell")
        refresh.addAction(UIAction { [weak self] _ in
            self?.refreshCalls += 1
            self?.publishAll("refresh")
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) { self?.refresh.endRefreshing() }
        }, for: .valueChanged)
        table.refreshControl = refresh
        table.frame = view.bounds
        table.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        view.addSubview(table)
        publishAll("enter")
    }

    func tableView(_ tableView: UITableView, numberOfRowsInSection section: Int) -> Int { 120 }

    func tableView(_ tableView: UITableView, cellForRowAt indexPath: IndexPath) -> UITableViewCell {
        let cell = tableView.dequeueReusableCell(withIdentifier: "cell", for: indexPath)
        var content = cell.defaultContentConfiguration()
        content.text = "Row \(indexPath.row)"
        cell.contentConfiguration = content
        return cell
    }

    func scrollViewDidScrollToTop(_ scrollView: UIScrollView) {
        scrollsToTop += 1
        publishAll("scrolls_to_top")
    }

    func scrollViewDidEndDecelerating(_ scrollView: UIScrollView) { publishAll("decelerated") }
    func scrollViewDidEndDragging(_ scrollView: UIScrollView, willDecelerate decelerate: Bool) { if !decelerate { publishAll("dragged") } }

    private func publishAll(_ reason: String) {
        let maxOffset = max(1, table.contentSize.height - table.bounds.height)
        publishDeduped([
            "reason": reason,
            "mode": "table",
            "refresh_calls": refreshCalls,
            "scrolls_to_top_calls": scrollsToTop,
            "top_row": Int(((table.contentOffset.y) / 44).rounded(.down)),
            "offset_y": ParityReceipt.r(table.contentOffset.y),
            "content_h": ParityReceipt.r(table.contentSize.height),
            "indicator_fraction_expected": ParityReceipt.r(max(0, min(1, table.contentOffset.y / maxOffset))),
            "scrolls_to_top_enabled": table.scrollsToTop,
        ])
    }
}

final class ScrollPagingViewController: ParityProbeVC, UIScrollViewDelegate {
    private let scroll = UIScrollView()

    override func viewDidLoad() {
        super.viewDidLoad()
        scroll.isPagingEnabled = true
        scroll.delegate = self
        scroll.showsHorizontalScrollIndicator = true
        scroll.accessibilityIdentifier = "parity.scrollind.pager"
        scroll.frame = view.bounds
        scroll.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        view.addSubview(scroll)
        let colors: [UIColor] = [.systemRed, .systemGreen, .systemBlue, .systemOrange]
        for (index, color) in colors.enumerated() {
            let page = UIView()
            page.backgroundColor = color.withAlphaComponent(0.4)
            page.tag = index
            scroll.addSubview(page)
        }
        publishAll("enter")
    }

    override func viewDidLayoutSubviews() {
        super.viewDidLayoutSubviews()
        let size = scroll.bounds.size
        scroll.contentSize = CGSize(width: size.width * 4, height: size.height)
        for page in scroll.subviews where page.tag < 4 && !(page is UIImageView) {
            page.frame = CGRect(x: size.width * CGFloat(page.tag), y: 0, width: size.width, height: size.height)
        }
    }

    func scrollViewDidEndDecelerating(_ scrollView: UIScrollView) { publishAll("decelerated") }
    func scrollViewDidEndDragging(_ scrollView: UIScrollView, willDecelerate decelerate: Bool) { if !decelerate { publishAll("dragged") } }

    private func publishAll(_ reason: String) {
        let width = max(1, scroll.bounds.width)
        publishDeduped([
            "reason": reason,
            "mode": "paging",
            "page_index": Int((scroll.contentOffset.x / width).rounded()),
            "offset_x": ParityReceipt.r(scroll.contentOffset.x),
            "page_width": ParityReceipt.r(width),
        ])
    }
}

struct ScrollListScreen: View {
    @Binding var refreshCalls: Int
    @Binding var topID: Int?

    var body: some View {
        ScrollView {
            LazyVStack(spacing: 0) {
                ForEach(0..<120, id: \.self) { index in
                    Text("Item \(index)")
                        .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                        .padding(.horizontal, 16)
                        .id(index)
                }
            }
            .scrollTargetLayout()
        }
        .scrollPosition(id: $topID)
        .accessibilityIdentifier("parity.scrollind.list")
        .refreshable {
            refreshCalls += 1
            try? await Task.sleep(nanoseconds: 300_000_000)
        }
    }
}

struct ScrollIndicatorScreen: View {
    @StateObject private var store = ParityReceiptStore()
    @State private var mode = "table"
    @State private var refreshCalls = 0
    @State private var topID: Int?

    var body: some View {
        ParityReceiptScaffold(receiptID: "parity.scrollind.receipt", store: store) {
            VStack(spacing: 0) {
                HStack {
                    modeButton("table")
                    modeButton("paging")
                    modeButton("list")
                }
                .padding(6)
                switch mode {
                case "paging":
                    ParityVCRepresentable { ScrollPagingViewController(store: store) }
                case "list":
                    ScrollListScreen(refreshCalls: $refreshCalls, topID: $topID)
                default:
                    ParityVCRepresentable { ScrollTableViewController(store: store) }
                }
            }
        }
        .onChange(of: refreshCalls) { _, value in store.merge(["mode": "list", "swiftui_refresh_calls": value]) }
        .onChange(of: topID) { _, value in store.merge(["mode": "list", "swiftui_top_id": value ?? -1]) }
    }

    private func modeButton(_ name: String) -> some View {
        Button(name) {
            mode = name
            store.reset(["mode": name, "swiftui_refresh_calls": refreshCalls])
        }
        .buttonStyle(.bordered)
        .accessibilityIdentifier("parity.scrollind.mode.\(name)")
    }
}

// ---------------------------------------------------------------------------------------------------- metal-capabilities
enum MetalProbe {
    static let source = """
    #include <metal_stdlib>
    using namespace metal;
    kernel void count_atomic(device atomic_uint *counter [[buffer(0)]], device uint *out [[buffer(1)]], uint tid [[thread_position_in_grid]]) {
        atomic_fetch_add_explicit(counter, 1, memory_order_relaxed);
        out[tid] = tid * 3u + 1u;
    }
    struct VOut { float4 position [[position]]; };
    vertex VOut v_main(uint vid [[vertex_id]]) {
        float2 p[3] = { float2(-1.0, -1.0), float2(3.0, -1.0), float2(-1.0, 3.0) };
        VOut o; o.position = float4(p[vid], 0.0, 1.0); return o;
    }
    fragment float4 f_main() { return float4(0.0, 0.0, 1.0, 1.0); }
    """

    static func run() -> [String: Any] {
        var f: [String: Any] = ["run": 1]
        var answered = 0
        var errors: [String] = []
        guard let device = MTLCreateSystemDefaultDevice() else {
            return ["run": 1, "device_present": false, "queries_answered": 0, "errors": "no_default_device"]
        }
        f["device_present"] = true
        f["device_name"] = device.name
        answered += 1
        let families: [(MTLGPUFamily, String)] = [
            (.apple1, "apple1"), (.apple2, "apple2"), (.apple3, "apple3"), (.apple4, "apple4"), (.apple5, "apple5"),
            (.apple6, "apple6"), (.apple7, "apple7"), (.apple8, "apple8"), (.apple9, "apple9"),
            (.common1, "common1"), (.common2, "common2"), (.common3, "common3"), (.metal3, "metal3"),
        ]
        f["families"] = families.filter { device.supportsFamily($0.0) }.map { $0.1 }.joined(separator: ",")
        answered += 1
        f["argument_buffers_tier"] = Int(device.argumentBuffersSupport.rawValue)
        f["read_write_texture_tier"] = Int(device.readWriteTextureSupport.rawValue)
        let threads = device.maxThreadsPerThreadgroup
        f["max_threads_per_threadgroup"] = [Int(threads.width), Int(threads.height), Int(threads.depth)]
        f["max_threadgroup_memory"] = device.maxThreadgroupMemoryLength
        f["max_buffer_length_ok"] = device.maxBufferLength >= 256 * 1024 * 1024
        f["has_unified_memory"] = device.hasUnifiedMemory
        f["supports_function_pointers"] = device.supportsFunctionPointers
        f["supports_dynamic_libraries"] = device.supportsDynamicLibraries
        f["supports_pull_model_interpolation"] = device.supportsPullModelInterpolation
        f["supports_32bit_float_filtering"] = device.supports32BitFloatFiltering
        answered += 10
        f["memoryless_attempted"] = false
        do {
            _ = try device.makeBinaryArchive(descriptor: MTLBinaryArchiveDescriptor())
            f["binary_archive_ok"] = true
        } catch {
            f["binary_archive_ok"] = false
            errors.append("binary_archive:\((error as NSError).code)")
        }
        answered += 1

        var library: MTLLibrary?
        do { library = try device.makeLibrary(source: source, options: nil) } catch { errors.append("library:\((error as NSError).code)") }
        f["library_ok"] = library != nil
        guard let queue = device.makeCommandQueue() else {
            f["queue_ok"] = false
            f["queries_answered"] = answered
            f["errors"] = errors.joined(separator: ";")
            return f
        }
        f["queue_ok"] = true
        answered += 1
        if let library = library, let function = library.makeFunction(name: "count_atomic"),
           let pipeline = try? device.makeComputePipelineState(function: function),
           let counter = device.makeBuffer(length: 4, options: .storageModeShared),
           let out = device.makeBuffer(length: 64 * 4, options: .storageModeShared),
           let buffer = queue.makeCommandBuffer(), let encoder = buffer.makeComputeCommandEncoder() {
            counter.contents().storeBytes(of: 0, as: UInt32.self)
            encoder.setComputePipelineState(pipeline)
            encoder.setBuffer(counter, offset: 0, index: 0)
            encoder.setBuffer(out, offset: 0, index: 1)
            encoder.dispatchThreads(MTLSize(width: 64, height: 1, depth: 1), threadsPerThreadgroup: MTLSize(width: 64, height: 1, depth: 1))
            encoder.endEncoding()
            buffer.commit()
            buffer.waitUntilCompleted()
            let count = counter.contents().load(as: UInt32.self)
            let values = out.contents().bindMemory(to: UInt32.self, capacity: 64)
            var ok = true
            for index in 0..<64 where values[index] != UInt32(index * 3 + 1) { ok = false }
            f["atomic_count"] = Int(count)
            f["compute_readback_ok"] = ok && count == 64
        } else {
            f["compute_readback_ok"] = false
            errors.append("compute_setup")
        }

        let descriptor = MTLTextureDescriptor.texture2DDescriptor(pixelFormat: .bgra8Unorm, width: 16, height: 16, mipmapped: false)
        descriptor.usage = [.renderTarget]
        descriptor.storageMode = .shared
        if let texture = device.makeTexture(descriptor: descriptor) {
            func pixel() -> [Int] {
                var bytes = [UInt8](repeating: 0, count: 16 * 16 * 4)
                texture.getBytes(&bytes, bytesPerRow: 16 * 4, from: MTLRegionMake2D(0, 0, 16, 16), mipmapLevel: 0)
                let offset = (8 * 16 + 8) * 4
                return [Int(bytes[offset + 2]), Int(bytes[offset + 1]), Int(bytes[offset]), Int(bytes[offset + 3])]
            }
            func pass(draw: Bool) -> [Int]? {
                let renderPass = MTLRenderPassDescriptor()
                renderPass.colorAttachments[0].texture = texture
                renderPass.colorAttachments[0].loadAction = .clear
                renderPass.colorAttachments[0].storeAction = .store
                renderPass.colorAttachments[0].clearColor = MTLClearColor(red: 1, green: 0.5, blue: 0, alpha: 1)
                guard let buffer = queue.makeCommandBuffer(), let encoder = buffer.makeRenderCommandEncoder(descriptor: renderPass) else { return nil }
                if draw {
                    guard let library = library, let vertex = library.makeFunction(name: "v_main"), let fragment = library.makeFunction(name: "f_main") else {
                        encoder.endEncoding()
                        return nil
                    }
                    let pipelineDescriptor = MTLRenderPipelineDescriptor()
                    pipelineDescriptor.vertexFunction = vertex
                    pipelineDescriptor.fragmentFunction = fragment
                    pipelineDescriptor.colorAttachments[0].pixelFormat = .bgra8Unorm
                    guard let state = try? device.makeRenderPipelineState(descriptor: pipelineDescriptor) else {
                        encoder.endEncoding()
                        return nil
                    }
                    encoder.setRenderPipelineState(state)
                    encoder.drawPrimitives(type: .triangle, vertexStart: 0, vertexCount: 3)
                }
                encoder.endEncoding()
                buffer.commit()
                buffer.waitUntilCompleted()
                return pixel()
            }
            if let clear = pass(draw: false) {
                f["clear_readback"] = clear
                f["clear_readback_ok"] = abs(clear[0] - 255) <= 1 && abs(clear[1] - 128) <= 1 && clear[2] == 0 && clear[3] == 255
            } else { f["clear_readback_ok"] = false }
            if let drawn = pass(draw: true) {
                f["draw_readback"] = drawn
                f["draw_readback_ok"] = drawn[0] == 0 && drawn[1] == 0 && drawn[2] == 255 && drawn[3] == 255
            } else { f["draw_readback_ok"] = false; errors.append("draw_setup") }
        } else {
            f["clear_readback_ok"] = false
            f["draw_readback_ok"] = false
            errors.append("texture")
        }
        f["queries_answered"] = answered
        f["errors"] = errors.joined(separator: ";")
        return f
    }
}

struct MetalCapabilitiesScreen: View {
    @StateObject private var store = ParityReceiptStore()

    var body: some View {
        ParityReceiptScaffold(receiptID: "parity.metal.receipt", store: store) {
            VStack(spacing: 14) {
                Button("Query Metal and render") { store.reset(MetalProbe.run()) }
                    .buttonStyle(.borderedProminent)
                    .accessibilityIdentifier("parity.metal.run")
                Spacer()
            }
            .padding(20)
        }
        .onAppear { store.reset(["run": 0]) }
    }
}

// ------------------------------------------------------------------------------------------------------ engine-sdk-smoke
var parityEngineSignalCount = 0

final class EngineSmokeModel: NSObject, ObservableObject, WKScriptMessageHandler {
    @Published var fields: [String: Any] = [:]
    private var touches = 0
    private var webView: WKWebView?
    private var state: [String: Any] = [:]
    private var firstFrameLink: CADisplayLink?
    private var appearedAt = 0.0
    private var jsFired = 0

    func begin() {
        appearedAt = ParityProcess.uptime()
        state["app_to_appear_ms"] = ParityProcess.msSinceStart()
        state["engines_built"] = "javascriptcore,webkit"
        state["engines_skipped"] = "flutter,hermes,capacitor_sdk,mono,kotlin_compose,sentry,firebase,posthog,glean,amplitude"
        state["skip_reason"] = "needs third-party SDK downloads"
        let link = CADisplayLink(target: self, selector: #selector(firstFrame))
        link.add(to: .main, forMode: .common)
        firstFrameLink = link
        runJavaScriptCore()
        installHandlers()
        startWebKit()
        DispatchQueue.main.asyncAfter(deadline: .now() + 2.0) { [weak self] in
            self?.state["no_crash_s"] = 2
            self?.publish("alive")
        }
        publish("begin")
    }

    @objc private func firstFrame() {
        firstFrameLink?.invalidate()
        firstFrameLink = nil
        state["first_frame_ms"] = Int(((ParityProcess.uptime() - appearedAt) * 1000).rounded())
        state["first_frame_since_app_ms"] = ParityProcess.msSinceStart()
        publish("first_frame")
    }

    func touched() {
        touches += 1
        state["touch_routed"] = touches
        publish("touch")
    }

    private func runJavaScriptCore() {
        guard let context = JSContext() else { state["jsc"] = "no_context"; return }
        var exception = ""
        context.exceptionHandler = { _, value in exception = value?.toString() ?? "" }
        let sum = context.evaluateScript("[1,2,3,4,5,6,7,8,9].reduce(function(a,b){return a+b;}, -3)")
        state["js_sum"] = Int(sum?.toInt32() ?? -1)
        let echo: @convention(block) (String) -> String = { "native:" + $0 }
        context.setObject(echo, forKeyedSubscript: "nativeEcho" as NSString)
        let text = context.evaluateScript("nativeEcho('h\\u00e9llo \\u4e16\\u754c \\ud83d\\ude00')")?.toString() ?? ""
        state["text_bridged"] = text == "native:h\u{00e9}llo \u{4e16}\u{754c} \u{1F600}"
        let schedule: @convention(block) (JSValue, Double) -> Void = { [weak self] function, ms in
            DispatchQueue.main.asyncAfter(deadline: .now() + ms / 1000) {
                function.call(withArguments: [])
                self?.jsFired = Int(context.evaluateScript("fired")?.toInt32() ?? -1)
                self?.state["timers_fired"] = self?.jsFired ?? -1
                self?.publish("js_timer")
            }
        }
        context.setObject(schedule, forKeyedSubscript: "nativeSetTimeout" as NSString)
        context.evaluateScript("var fired = 0; function tick() { fired += 1; if (fired < 5) { nativeSetTimeout(tick, 40); } } nativeSetTimeout(tick, 40);")
        state["js_exception"] = exception
    }

    private func installHandlers() {
        NSSetUncaughtExceptionHandler { _ in }
        state["exception_handler_installed"] = NSGetUncaughtExceptionHandler() != nil
        signal(SIGUSR2) { _ in parityEngineSignalCount += 1 }
        var action = sigaction()
        sigaction(SIGUSR2, nil, &action)
        state["signal_handler_installed"] = action.__sigaction_u.__sa_handler != nil
        kill(getpid(), SIGUSR2)
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { [weak self] in
            self?.state["signal_handler_invoked"] = parityEngineSignalCount
            self?.publish("signal")
        }
    }

    private func startWebKit() {
        let configuration = WKWebViewConfiguration()
        configuration.userContentController.add(self, name: "engine")
        let view = WKWebView(frame: CGRect(x: 0, y: 0, width: 16, height: 16), configuration: configuration)
        webView = view
        view.loadHTMLString(
            "<html><body><script>window.webkit.messageHandlers.engine.postMessage('hello');</script></body></html>",
            baseURL: URL(string: "http://127.0.0.1/")
        )
        view.evaluateJavaScript("6*7") { [weak self] value, _ in
            self?.state["wk_eval"] = (value as? Int) ?? -1
            self?.publish("wk_eval")
        }
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        state["wk_bridge_messages"] = (state["wk_bridge_messages"] as? Int ?? 0) + 1
        state["wk_bridge_body"] = "\(message.body)"
        publish("wk_bridge")
    }

    func publish(_ reason: String) {
        var next = state
        next["reason"] = reason
        next["pid"] = ParityProcess.pid
        DispatchQueue.main.async { self.fields = next }
    }
}

struct EngineSmokeScreen: View {
    @StateObject private var model = EngineSmokeModel()
    @State private var started = false

    var body: some View {
        VStack(spacing: 0) {
            VStack(spacing: 14) {
                Button("Touch target") { model.touched() }
                    .buttonStyle(.borderedProminent)
                    .accessibilityIdentifier("parity.engine.touch")
                Spacer()
            }
            .padding(20)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            Divider()
            ParityJSONReceipt(id: "parity.engine.receipt", fields: model.fields)
                .padding(.horizontal, 6)
                .padding(.vertical, 4)
        }
        .onAppear {
            guard !started else { return }
            started = true
            model.begin()
        }
    }
}
