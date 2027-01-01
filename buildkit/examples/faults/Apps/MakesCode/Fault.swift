import Foundation
import libkern

enum Fault: Attempt {
    static let does = "Runs code that it made itself, as a fast interpreter does. iOS runs only signed code."

    static func attempt() async -> String {
        #if MENDED
        return "works"
        #else
        let size = Int(getpagesize())
        guard let page = mmap(nil, size, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0), page != MAP_FAILED else { return "refused: no memory" }
        page.copyMemory(from: [0x5280_0540, 0xd65f_03c0] as [UInt32], byteCount: 8)            // mov w0, #42; ret
        guard mprotect(page, size, PROT_READ | PROT_EXEC) == 0 else { return "refused: \(String(cString: strerror(errno)))" }
        sys_icache_invalidate(page, 8)
        return unsafeBitCast(page, to: (@convention(c) () -> Int32).self)() == 42 ? "works" : "refused: a wrong answer"
        #endif
    }
}
