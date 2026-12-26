import Foundation
import os

enum Fault: Attempt {
    static let does = "Reads a large file into memory. An iPhone with 6 GB ends an app somewhere above 3."

    static func attempt() async -> String {
        #if MENDED
        let wanted = 200
        #else
        let wanted = 4000
        #endif
        var held: [UnsafeMutableRawPointer] = []
        defer { for one in held { munmap(one, 100 << 20) } }
        for taken in stride(from: 0, to: wanted, by: 100) {
            guard let part = mmap(nil, 100 << 20, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0), part != MAP_FAILED else { return "refused after \(taken) MB" }
            held.append(part)
            // every page with content of its own, so that nothing can fold or squeeze it
            var number = UInt64(taken + 1) &* 0x9E37_79B9_7F4A_7C15
            let words = part.assumingMemoryBound(to: UInt64.self)
            for at in 0..<(100 << 17) { number ^= number << 13; number ^= number >> 7; number ^= number << 17; words[at] = number }
        }
        return "works"
    }
}
