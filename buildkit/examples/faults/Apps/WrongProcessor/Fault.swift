import Foundation

enum Fault: Attempt {
    static let does = "Uses a ready-made library. In the iPhone build it is the one for arm64e, and the app is arm64."

    static func attempt() async -> String {
        guard let library = dlopen(Bundle.main.bundlePath + "/Frameworks/Ready.framework/Ready", RTLD_NOW) else { return "refused: \(String(cString: dlerror()))" }
        guard let answer = dlsym(library, "ready_answer") else { return "refused: no function in it" }
        return unsafeBitCast(answer, to: (@convention(c) () -> Int32).self)() == 42 ? "works" : "refused: a wrong answer"
    }
}
