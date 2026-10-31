// Runtime fixture only: no app, UI, input, rendering, or parity qualification.
// Compile with -Onone -parse-as-library for the pinned 64-bit Swift target.
// Pass one printable nonce argument. Any failed check traps through fatalError.

final class LifetimeCounts {
    var created = 0
    var deinitialized = 0
    var addressChecks = 0
}

final class LifetimePayload {
    let value: Int
    let counts: LifetimeCounts
    init(_ value: Int, _ counts: LifetimeCounts) {
        self.value = value
        self.counts = counts
        counts.created += 1
    }
    deinit { counts.deinitialized += 1 }
}

final class LifetimeWeakSlot {
    weak var payload: LifetimePayload?
    var identity: ObjectIdentifier?
    var address: UInt = 0
}

@inline(never)
func lifetimeCheck(_ condition: Bool, _ message: String) {
    if !condition { fatalError("swift-optional-lifetime failure: \(message)") }
}

// T remains generic here; -Onone preserves Optional<T>'s value-witness copy.
@inline(never)
func copyLifetimeOptional<T>(_ source: T?) -> T? { source }

@inline(never)
func recordLifetimeSource(_ source: LifetimePayload?, _ slot: LifetimeWeakSlot) {
    guard let payload = source else { fatalError("missing source payload") }
    let address = UInt(bitPattern: Unmanaged.passUnretained(payload).toOpaque())
    lifetimeCheck(address >= 0x1_0000_0000 && address < 0x8000_0000_0000,
                  "object address outside [4 GiB, 2^47): \(String(address, radix: 16))")
    slot.payload = payload
    slot.identity = ObjectIdentifier(payload)
    slot.address = address
    payload.counts.addressChecks += 1
}

@inline(never)
func makeLifetimeCopies(_ round: Int, _ counts: LifetimeCounts,
                        _ first: LifetimeWeakSlot, _ second: LifetimeWeakSlot)
    -> (LifetimePayload?, LifetimePayload?) {
    let sourceA: LifetimePayload? = LifetimePayload(round * 2, counts)
    let sourceB: LifetimePayload? = LifetimePayload(round * 2 + 1, counts)
    recordLifetimeSource(sourceA, first)
    recordLifetimeSource(sourceB, second)
    lifetimeCheck(first.identity != second.identity, "source identities alias")
    return (copyLifetimeOptional(sourceA), copyLifetimeOptional(sourceB))
    // Both original source owners and all recording temporaries die on return.
}

@inline(never)
func ownLifetimeCopies(_ round: Int, _ counts: LifetimeCounts,
                       _ first: LifetimeWeakSlot, _ second: LifetimeWeakSlot) {
    let copies = makeLifetimeCopies(round, counts, first, second)
    lifetimeCheck(counts.created == (round + 1) * 2, "creation count after copy")
    lifetimeCheck(counts.deinitialized == round * 2,
                  "payload destroyed while copied Optional remains live")
    withExtendedLifetime(copies) {
        guard let a = copies.0, let b = copies.1 else {
            fatalError("copied Optional lost a payload")
        }
        lifetimeCheck(a.value == round * 2 && b.value == round * 2 + 1,
                      "copied values differ")
        lifetimeCheck(a !== b, "copied identities alias")
        lifetimeCheck(ObjectIdentifier(a) == first.identity &&
                      ObjectIdentifier(b) == second.identity, "copy changed identity")
        lifetimeCheck(first.payload === a && second.payload === b,
                      "weak references do not identify live copies")
        lifetimeCheck(counts.deinitialized == round * 2, "live payload deinitialized")
    }
    // No strong payload reference escapes this function.
}

@main
struct SwiftOptionalLifetimeFixture {
    static func main() {
        let arguments = CommandLine.arguments
        lifetimeCheck(arguments.count == 2, "pass exactly one nonce argument")
        let nonce = arguments[1]
        lifetimeCheck((1...128).contains(nonce.utf8.count) &&
                      nonce.utf8.allSatisfy { $0 >= 33 && $0 <= 126 }, "invalid nonce")
        let rounds = 24
        let counts = LifetimeCounts()
        var weakCleared = 0
        print("swift-optional-lifetime begin nonce=\(nonce) rounds=\(rounds) fixture_only=true")
        for round in 0..<rounds {
            let first = LifetimeWeakSlot(), second = LifetimeWeakSlot()
            ownLifetimeCopies(round, counts, first, second)
            lifetimeCheck(first.payload == nil && second.payload == nil,
                          "weak payload survived owning function return")
            lifetimeCheck(counts.deinitialized == (round + 1) * 2, "deinit count after scope")
            weakCleared += 2
            print("swift-optional-lifetime round=\(round) nonce=\(nonce) addresses=\(String(first.address, radix: 16)),\(String(second.address, radix: 16)) weak_cleared=2")
        }
        lifetimeCheck(counts.created == 48 && counts.deinitialized == 48 &&
                      counts.addressChecks == 48 && weakCleared == 48, "final counters")
        print("swift-optional-lifetime pass nonce=\(nonce) rounds=24 created=48 deinitialized=48 address_checks=48 weak_cleared=48 ui_passed=false parity_passed=false app_qualified=false")
    }
}
