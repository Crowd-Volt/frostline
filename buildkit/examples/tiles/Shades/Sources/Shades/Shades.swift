import Metal

/// A package that brings a Metal library of its own, as packages for arithmetic on arrays do.
public enum Shades {
    public static func library(_ device: MTLDevice) -> MTLLibrary? { try? device.makeDefaultLibrary(bundle: .module) }
}
