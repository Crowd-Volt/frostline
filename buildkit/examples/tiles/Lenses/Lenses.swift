import CoreImage

/// Core Image kernels that live in this framework's own Metal library.
public enum Lenses {
    final class Here {}

    static func library() throws -> Data {
        guard let url = Bundle(for: Here.self).url(forResource: "default", withExtension: "metallib") else { throw CocoaError(.fileNoSuchFile) }
        return try Data(contentsOf: url)
    }

    public static func warm(_ image: CIImage, by amount: Float) throws -> CIImage? {
        try CIColorKernel(functionName: "warm", fromMetalLibraryData: library()).apply(extent: image.extent, arguments: [image, amount])
    }

    public static func pairs(_ image: CIImage, distance: Float) throws -> CIImage? {
        try CIKernel(functionName: "pairs", fromMetalLibraryData: library()).apply(extent: image.extent, roiCallback: { _, box in box.insetBy(dx: CGFloat(-distance), dy: 0) }, arguments: [image, distance])
    }

    public static func lean(_ image: CIImage, by amount: Float) throws -> CIImage? {
        try CIWarpKernel(functionName: "lean", fromMetalLibraryData: library()).apply(extent: image.extent, roiCallback: { _, box in box.insetBy(dx: -box.height, dy: 0) }, image: image, arguments: [amount])
    }
}
