import Foundation
import Security

enum Fault: Attempt {
    static let does = "Puts a password where a second app of the same maker can read it."

    static func attempt() async -> String {
        let item: [CFString: Any] = [kSecClass: kSecClassGenericPassword, kSecAttrService: "faults", kSecAttrAccount: "someone", kSecAttrAccessGroup: "dev.example.faults.shared"]
        SecItemDelete(item as CFDictionary)
        let status = SecItemAdd(item.merging([kSecValueData: Data("secret".utf8)]) { $1 } as CFDictionary, nil)
        return status == errSecSuccess ? "works" : "refused: \(status) \(SecCopyErrorMessageString(status, nil) as String? ?? "")"
    }
}
