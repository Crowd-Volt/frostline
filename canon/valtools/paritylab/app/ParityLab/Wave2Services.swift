// Wave2Services.swift (Lab 2, ParityLab Wave 2): nw-loopback, tls-trust, coredata-migrate, file-atomic, keychain,
// pasteboard, deep-link. Each screen has one explicit Run button and publishes ONE structured receipt; loopback
// 127.0.0.1 only, pinned clock and seed, state wiped on every route entry.
import CoreData
import Network
import Security
import SwiftUI
import UIKit

/// Shared scaffold for the "press Run, read a receipt" probes.
private struct RunnerScreen: View {
    let receiptID: String
    let runID: String
    let title: String
    let initial: [String: Any]
    let run: (ParityReceiptStore) -> Void
    @StateObject private var store = ParityReceiptStore()

    init(receiptID: String, runID: String, title: String, initial: [String: Any], run: @escaping (ParityReceiptStore) -> Void) {
        self.receiptID = receiptID
        self.runID = runID
        self.title = title
        self.initial = initial
        self.run = run
    }

    var body: some View {
        ParityReceiptScaffold(receiptID: receiptID, store: store) {
            VStack(spacing: 14) {
                Button(title) { run(store) }
                    .buttonStyle(.borderedProminent)
                    .accessibilityIdentifier(runID)
                Spacer()
            }
            .padding(20)
        }
        .onAppear { store.reset(initial) }
    }
}

// ------------------------------------------------------------------------------------------------------------ nw-loopback
final class NWLoopbackRunner {
    private let store: ParityReceiptStore
    private let queue = DispatchQueue(label: "dev.frostline.parity.nw")
    private var listener: NWListener?
    private var client: NWConnection?
    private var server: NWConnection?
    private var fields: [String: Any] = [:]
    private var finished = false

    init(store: ParityReceiptStore) { self.store = store }

    private func set(_ updates: [String: Any]) {
        queue.async {
            for (key, value) in updates { self.fields[key] = value }
            self.store.merge(self.fields)
        }
    }

    private func finish(_ reason: String) {
        queue.async {
            guard !self.finished else { return }
            self.finished = true
            self.fields["done"] = reason
            self.client?.cancel()
            self.server?.cancel()
            self.listener?.cancel()
            self.store.merge(self.fields)
        }
    }

    func run() {
        queue.async {
            self.fields = ["run": 1, "payload": "ping:\(ParityClock.seed)"]
            self.finished = false
        }
        let parameters = NWParameters.tcp
        parameters.requiredLocalEndpoint = NWEndpoint.hostPort(host: .ipv4(.loopback), port: .any)
        guard let listener = try? NWListener(using: parameters) else {
            set(["listener": "init_failed"])
            finish("listener_init_failed")
            return
        }
        self.listener = listener
        listener.newConnectionHandler = { [weak self] connection in
            guard let self = self else { return }
            self.server = connection
            connection.start(queue: self.queue)
            connection.receive(minimumIncompleteLength: 1, maximumLength: 256) { data, _, _, error in
                let text = data.flatMap { String(data: $0, encoding: .utf8) } ?? ""
                self.set(["server_got": text, "server_error": error.map { "\($0)" } ?? "none"])
                let reply = text.replacingOccurrences(of: "ping", with: "pong")
                connection.send(content: reply.data(using: .utf8), completion: .contentProcessed { sendError in
                    self.set(["server_sent": reply.utf8.count, "server_send_error": sendError.map { "\($0)" } ?? "none"])
                })
            }
        }
        listener.stateUpdateHandler = { [weak self] state in
            guard let self = self else { return }
            switch state {
            case .ready:
                let port = listener.port?.rawValue ?? 0
                self.set(["listener": "ready", "port_assigned": port > 0])
                self.startClient(port: port)
            case .failed(let error):
                self.set(["listener": "failed:\(error)"])
                self.finish("listener_failed")
            case .cancelled:
                self.set(["listener": "cancelled"])
            default:
                break
            }
        }
        listener.start(queue: queue)
        queue.asyncAfter(deadline: .now() + 5) { [weak self] in
            guard let self = self, !self.finished else { return }
            self.fields["error"] = "timeout"
            self.finish("timeout")
        }
    }

    private func startClient(port: UInt16) {
        guard let nwPort = NWEndpoint.Port(rawValue: port) else {
            set(["client": "bad_port"])
            finish("bad_port")
            return
        }
        let connection = NWConnection(host: "127.0.0.1", port: nwPort, using: .tcp)
        client = connection
        connection.stateUpdateHandler = { [weak self] state in
            guard let self = self else { return }
            switch state {
            case .ready:
                let path = connection.currentPath
                self.set([
                    "client": "ready",
                    "path_status": path.map { "\($0.status)" } ?? "none",
                    "path_is_loopback": path?.usesInterfaceType(.loopback) ?? false,
                ])
                connection.send(content: "ping:\(ParityClock.seed)".data(using: .utf8), completion: .contentProcessed { error in
                    self.set(["client_sent": 1, "client_send_error": error.map { "\($0)" } ?? "none"])
                })
                connection.receive(minimumIncompleteLength: 1, maximumLength: 256) { data, _, _, error in
                    let text = data.flatMap { String(data: $0, encoding: .utf8) } ?? ""
                    self.set(["reply": text, "client_error": error.map { "\($0)" } ?? "none", "bytes_in": text.utf8.count])
                    self.finish("roundtrip")
                }
            case .failed(let error):
                self.set(["client": "failed:\(error)"])
                self.finish("client_failed")
            case .waiting(let error):
                self.set(["client": "waiting:\(error)"])
            default:
                break
            }
        }
        connection.start(queue: queue)
    }
}

struct NWLoopbackScreen: View {
    @State private var runner: NWLoopbackRunner?

    var body: some View {
        RunnerScreen(
            receiptID: "parity.nw.receipt",
            runID: "parity.nw.run",
            title: "Run Loopback",
            initial: ["run": 0, "done": "idle"]
        ) { store in
            let next = NWLoopbackRunner(store: store)
            runner = next
            next.run()
        }
    }
}

// -------------------------------------------------------------------------------------------------------------- tls-trust
// TEST-ONLY self-signed fixture identity (CN "ParityLab TLS Fixture (test only)", SAN IP:127.0.0.1 + DNS:localhost, EKU
// serverAuth, validity 2025-12-01..2026-12-31, the verify date is pinned to 2026-01-01). Apple's TLS policy rejects a
// server cert with a lifetime over 398 days or without serverAuth as "not standards compliant" (-67901), so the first
// fixture (100-year, no EKU) failed on iOS 26.5 itself. It protects nothing: the key exists only to exercise the
// Security/trustd path on loopback. Only this app's own listener serves it and only TLSTrustRunner's challenge anchors it
// (SecTrustSetAnchorCertificatesOnly); it is never added to a keychain or trust store, so nothing outside one run trusts it.
// The public export ships this one key by exact path and hash; any other key material stays refused.
private let fixtureP12Base64 = """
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
"""

enum TLSFixture {
    static func identityAndCertificate() -> (SecIdentity, SecCertificate)? {
        let clean = fixtureP12Base64.filter { !$0.isWhitespace }
        guard let data = Data(base64Encoded: clean) else { return nil }
        var items: CFArray?
        let status = SecPKCS12Import(data as CFData, [kSecImportExportPassphrase as String: "parity"] as CFDictionary, &items)
        guard status == errSecSuccess,
              let array = items as? [[String: Any]],
              let first = array.first,
              let identityRef = first[kSecImportItemIdentity as String] else { return nil }
        let identity = identityRef as! SecIdentity
        var certificate: SecCertificate?
        SecIdentityCopyCertificate(identity, &certificate)
        guard let cert = certificate else { return nil }
        return (identity, cert)
    }
}

final class TLSTrustRunner: NSObject, URLSessionDelegate {
    private let store: ParityReceiptStore
    private let queue = DispatchQueue(label: "dev.frostline.parity.tls")
    private var listener: NWListener?
    private var connections: [NWConnection] = []
    private var fields: [String: Any] = [:]
    private var session: URLSession?
    private var pinned = false
    private var certificate: SecCertificate?
    private var evaluations: [String] = []

    init(store: ParityReceiptStore) {
        self.store = store
        super.init()
    }

    private func set(_ updates: [String: Any]) {
        queue.async {
            for (key, value) in updates { self.fields[key] = value }
            self.store.merge(self.fields)
        }
    }

    func run() {
        guard let (identity, cert) = TLSFixture.identityAndCertificate(),
              let secIdentity = sec_identity_create(identity) else {
            set(["fixture": "identity_import_failed"])
            return
        }
        certificate = cert
        set(["fixture": "ok", "verify_date": ParityClock.iso])
        let tls = NWProtocolTLS.Options()
        sec_protocol_options_set_local_identity(tls.securityProtocolOptions, secIdentity)
        let parameters = NWParameters(tls: tls, tcp: NWProtocolTCP.Options())
        parameters.requiredLocalEndpoint = NWEndpoint.hostPort(host: .ipv4(.loopback), port: .any)
        guard let listener = try? NWListener(using: parameters) else {
            set(["listener": "init_failed"])
            return
        }
        self.listener = listener
        listener.newConnectionHandler = { [weak self] connection in
            guard let self = self else { return }
            self.connections.append(connection)
            connection.start(queue: self.queue)
            connection.receive(minimumIncompleteLength: 1, maximumLength: 2048) { data, _, _, _ in
                let body = "tls-ok"
                let response = "HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: \(body.utf8.count)\r\nConnection: close\r\n\r\n\(body)"
                connection.send(content: response.data(using: .utf8), isComplete: true, completion: .contentProcessed { _ in
                    connection.cancel()
                })
                self.set(["server_saw_request": data != nil])
            }
        }
        listener.stateUpdateHandler = { [weak self] state in
            guard let self = self else { return }
            switch state {
            case .ready:
                self.set(["listener": "ready"])
                self.fetch(port: listener.port?.rawValue ?? 0, pinned: false)
            case .failed(let error):
                self.set(["listener": "failed:\(error)"])
            default:
                break
            }
        }
        listener.start(queue: queue)
        queue.asyncAfter(deadline: .now() + 6) { [weak self] in
            guard let self = self else { return }
            if self.fields["done"] == nil {
                self.fields["done"] = "timeout"
                self.store.merge(self.fields)
            }
            self.listener?.cancel()
        }
    }

    /// Leg 1 (`pinned == false`): default evaluation must reject the self-signed leaf. Leg 2: anchored evaluation must accept it.
    private func fetch(port: UInt16, pinned: Bool) {
        self.pinned = pinned
        guard let url = URL(string: "https://127.0.0.1:\(port)/tls") else { return }
        let configuration = URLSessionConfiguration.ephemeral
        configuration.timeoutIntervalForRequest = 4
        let session = URLSession(configuration: configuration, delegate: self, delegateQueue: nil)
        self.session = session
        session.dataTask(with: url) { [weak self] data, response, error in
            guard let self = self else { return }
            let leg = pinned ? "pinned" : "default"
            var updates: [String: Any] = [
                "\(leg)_status": (response as? HTTPURLResponse)?.statusCode ?? 0,
                "\(leg)_body": data.flatMap { String(data: $0, encoding: .utf8) } ?? "",
                "\(leg)_error": error.map { "\(($0 as NSError).domain)#\(($0 as NSError).code)" } ?? "none",
            ]
            if !pinned {
                updates["default_rejected"] = error != nil
                self.set(updates)
                self.fetch(port: port, pinned: true)
            } else {
                updates["done"] = "roundtrip"
                self.set(updates)
            }
        }.resume()
    }

    func urlSession(
        _ session: URLSession,
        didReceive challenge: URLAuthenticationChallenge,
        completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void
    ) {
        guard challenge.protectionSpace.authenticationMethod == NSURLAuthenticationMethodServerTrust,
              let trust = challenge.protectionSpace.serverTrust else {
            completionHandler(.performDefaultHandling, nil)
            return
        }
        SecTrustSetVerifyDate(trust, ParityClock.pinnedDate as CFDate)
        if !pinned {
            // Default policy + system roots: the fixture leaf is self-signed and must NOT evaluate as trusted.
            var cfError: CFError?
            let ok = SecTrustEvaluateWithError(trust, &cfError)
            set(["default_eval_ok": ok, "default_eval_error": cfError.map { "\(CFErrorGetCode($0))" } ?? "none"])
            completionHandler(ok ? .useCredential : .cancelAuthenticationChallenge, ok ? URLCredential(trust: trust) : nil)
            return
        }
        guard let certificate = certificate else {
            completionHandler(.cancelAuthenticationChallenge, nil)
            return
        }
        SecTrustSetAnchorCertificates(trust, [certificate] as CFArray)
        SecTrustSetAnchorCertificatesOnly(trust, true)
        SecTrustSetPolicies(trust, SecPolicyCreateSSL(true, "127.0.0.1" as CFString))
        var cfError: CFError?
        let ok = SecTrustEvaluateWithError(trust, &cfError)
        set(["pinned_eval_ok": ok, "pinned_eval_error": cfError.map { "\(CFErrorGetCode($0))" } ?? "none"])
        completionHandler(ok ? .useCredential : .cancelAuthenticationChallenge, ok ? URLCredential(trust: trust) : nil)
    }
}

struct TLSTrustScreen: View {
    @State private var runner: TLSTrustRunner?

    var body: some View {
        RunnerScreen(
            receiptID: "parity.tls.receipt",
            runID: "parity.tls.run",
            title: "Run TLS Trust",
            initial: ["done": "idle"]
        ) { store in
            let next = TLSTrustRunner(store: store)
            runner = next
            next.run()
        }
    }
}

// ------------------------------------------------------------------------------------------------------- coredata-migrate
enum CoreDataProbe {
    static func model(version: Int) -> NSManagedObjectModel {
        let model = NSManagedObjectModel()
        let entity = NSEntityDescription()
        entity.name = "Note"
        entity.managedObjectClassName = NSStringFromClass(NSManagedObject.self)
        let noteID = NSAttributeDescription()
        noteID.name = "noteID"
        noteID.attributeType = .integer64AttributeType
        noteID.isOptional = false
        noteID.defaultValue = 0
        let title = NSAttributeDescription()
        title.name = "title"
        title.attributeType = .stringAttributeType
        title.isOptional = false
        title.defaultValue = ""
        var properties: [NSPropertyDescription] = [noteID, title]
        if version >= 2 {
            let body = NSAttributeDescription()
            body.name = "body"
            body.attributeType = .stringAttributeType
            body.isOptional = true
            body.defaultValue = "migrated-default"
            properties.append(body)
        }
        entity.properties = properties
        model.entities = [entity]
        return model
    }

    static func open(_ model: NSManagedObjectModel, at url: URL) throws -> NSPersistentStoreCoordinator {
        let coordinator = NSPersistentStoreCoordinator(managedObjectModel: model)
        let options: [AnyHashable: Any] = [NSSQLitePragmasOption: ["journal_mode": "DELETE"]]
        try coordinator.addPersistentStore(ofType: NSSQLiteStoreType, configurationName: nil, at: url, options: options)
        return coordinator
    }

    static func context(_ coordinator: NSPersistentStoreCoordinator) -> NSManagedObjectContext {
        let context = NSManagedObjectContext(concurrencyType: .privateQueueConcurrencyType)
        context.persistentStoreCoordinator = coordinator
        return context
    }

    static func rows(_ context: NSManagedObjectContext) throws -> [NSManagedObject] {
        let request = NSFetchRequest<NSManagedObject>(entityName: "Note")
        request.sortDescriptors = [NSSortDescriptor(key: "noteID", ascending: true)]
        var result: [NSManagedObject] = []
        var failure: Error?
        context.performAndWait {
            do { result = try context.fetch(request) } catch { failure = error }
        }
        if let failure = failure { throw failure }
        return result
    }

    static func run() -> [String: Any] {
        var receipt: [String: Any] = [:]
        let dir = ParityScratch.fresh("coredata-migrate")
        let v1URL = dir.appendingPathComponent("notes-v1.sqlite")
        let v2URL = dir.appendingPathComponent("notes-v2.sqlite")
        do {
            // v1: create + insert 5 rows.
            let v1 = model(version: 1)
            var coordinator = try open(v1, at: v1URL)
            var ctx = context(coordinator)
            var saveError: Error?
            ctx.performAndWait {
                for i in 1...5 {
                    let note = NSEntityDescription.insertNewObject(forEntityName: "Note", into: ctx)
                    note.setValue(Int64(i), forKey: "noteID")
                    note.setValue("note-\(i)", forKey: "title")
                }
                do { try ctx.save() } catch { saveError = error }
            }
            if let saveError = saveError { throw saveError }
            receipt["v1_inserted"] = try rows(ctx).count
            receipt["sqlite_v1_exists"] = FileManager.default.fileExists(atPath: v1URL.path)
            for store in coordinator.persistentStores { try coordinator.remove(store) }

            // Lightweight migration v1 -> v2 (adds `body`, default "migrated-default").
            let v2 = model(version: 2)
            let mapping = try NSMappingModel.inferredMappingModel(forSourceModel: v1, destinationModel: v2)
            let manager = NSMigrationManager(sourceModel: v1, destinationModel: v2)
            try manager.migrateStore(
                from: v1URL, sourceType: NSSQLiteStoreType, options: nil, with: mapping,
                toDestinationURL: v2URL, destinationType: NSSQLiteStoreType, destinationOptions: nil
            )
            receipt["migrated"] = FileManager.default.fileExists(atPath: v2URL.path)

            coordinator = try open(v2, at: v2URL)
            ctx = context(coordinator)
            let migrated = try rows(ctx)
            receipt["after_migrate_count"] = migrated.count
            receipt["after_migrate_body_default"] = migrated.first?.value(forKey: "body") as? String ?? "nil"
            receipt["after_migrate_titles"] = migrated.map { ($0.value(forKey: "title") as? String) ?? "?" }

            // CRUD: update row 2, delete row 5, insert row 6, save.
            ctx.performAndWait {
                for row in migrated {
                    let id = (row.value(forKey: "noteID") as? Int64) ?? 0
                    if id == 2 { row.setValue("note-2-edited", forKey: "title"); row.setValue("body-2", forKey: "body") }
                    if id == 5 { ctx.delete(row) }
                }
                let extra = NSEntityDescription.insertNewObject(forEntityName: "Note", into: ctx)
                extra.setValue(Int64(6), forKey: "noteID")
                extra.setValue("note-6", forKey: "title")
                do { try ctx.save() } catch { saveError = error }
            }
            if let saveError = saveError { throw saveError }
            receipt["after_edit_count"] = try rows(ctx).count
            for store in coordinator.persistentStores { try coordinator.remove(store) }

            // Reopen: persistence survived the close.
            coordinator = try open(v2, at: v2URL)
            ctx = context(coordinator)
            let reopened = try rows(ctx)
            receipt["reopen_count"] = reopened.count
            receipt["reopen_ids"] = reopened.map { Int(($0.value(forKey: "noteID") as? Int64) ?? -1) }
            receipt["reopen_title_2"] = reopened.first(where: { ($0.value(forKey: "noteID") as? Int64) == 2 })?.value(forKey: "title") as? String ?? "nil"
            receipt["reopen_body_2"] = reopened.first(where: { ($0.value(forKey: "noteID") as? Int64) == 2 })?.value(forKey: "body") as? String ?? "nil"
            receipt["sqlite_v2_bytes_nonzero"] = ((try? FileManager.default.attributesOfItem(atPath: v2URL.path)[.size] as? Int) ?? 0) > 0
            for store in coordinator.persistentStores { try coordinator.remove(store) }
            receipt["error"] = "none"
        } catch {
            receipt["error"] = "\((error as NSError).domain)#\((error as NSError).code)"
        }
        receipt["done"] = "complete"
        return receipt
    }
}

struct CoreDataMigrateScreen: View {
    var body: some View {
        RunnerScreen(
            receiptID: "parity.cd.receipt",
            runID: "parity.cd.run",
            title: "Run Core Data",
            initial: ["done": "idle"]
        ) { store in
            DispatchQueue.global(qos: .userInitiated).async { store.merge(CoreDataProbe.run()) }
        }
    }
}

// ------------------------------------------------------------------------------------------------------------ file-atomic
enum FileAtomicProbe {
    static func run() -> [String: Any] {
        var receipt: [String: Any] = [:]
        let fm = FileManager.default
        let dir = ParityScratch.fresh("file-atomic")
        let a = dir.appendingPathComponent("a.txt")
        let b = dir.appendingPathComponent("b.txt")
        let tmp = dir.appendingPathComponent("tmp-replacement.txt")
        func text(_ url: URL) -> String { (try? String(contentsOf: url, encoding: .utf8)) ?? "<missing>" }
        do {
            // 1. Atomic write.
            try Data("v1".utf8).write(to: a, options: .atomic)
            receipt["atomic_write"] = text(a)

            // 2. replaceItemAt swaps the temp in and removes it.
            try Data("v2".utf8).write(to: tmp)
            let replaced = try fm.replaceItemAt(a, withItemAt: tmp)
            receipt["replace_item_text"] = text(a)
            receipt["replace_item_returned_dest"] = replaced?.lastPathComponent ?? "nil"
            receipt["replace_temp_gone"] = !fm.fileExists(atPath: tmp.path)

            // 3. POSIX rename over an existing file.
            try Data("v3".utf8).write(to: tmp)
            let renameRC = rename(tmp.path, a.path)
            receipt["rename_rc"] = Int(renameRC)
            receipt["rename_text"] = text(a)

            // 4. renameatx_np RENAME_SWAP (APFS atomic exchange).
            try Data("swap-a".utf8).write(to: a)
            try Data("swap-b".utf8).write(to: b)
            let swapRC = renameatx_np(AT_FDCWD, a.path, AT_FDCWD, b.path, UInt32(0x2))
            let swapErrno = swapRC == 0 ? 0 : Int(errno)
            receipt["swap_rc"] = Int(swapRC)
            receipt["swap_errno"] = swapErrno
            receipt["swap_a"] = text(a)
            receipt["swap_b"] = text(b)

            // 5. RENAME_EXCL must refuse an existing destination.
            try Data("excl-src".utf8).write(to: tmp)
            let exclRC = renameatx_np(AT_FDCWD, tmp.path, AT_FDCWD, a.path, UInt32(0x4))
            receipt["excl_rc"] = Int(exclRC)
            receipt["excl_errno"] = exclRC == 0 ? 0 : Int(errno)
            try? fm.removeItem(at: tmp)

            // 6. xattr roundtrip.
            let name = "dev.frostline.parity"
            let value = Array("xattr-value".utf8)
            let setRC = setxattr(a.path, name, value, value.count, 0, 0)
            var readBack = [UInt8](repeating: 0, count: 64)
            let readCount = getxattr(a.path, name, &readBack, readBack.count, 0, 0)
            receipt["xattr_set_rc"] = Int(setRC)
            receipt["xattr_read_len"] = Int(readCount)
            receipt["xattr_value"] = readCount > 0 ? String(decoding: readBack.prefix(readCount), as: UTF8.self) : "<none>"
            let listLen = listxattr(a.path, nil, 0, 0)
            receipt["xattr_list_has_name"] = listLen > 0

            // 7. Pinned modification date.
            try fm.setAttributes([.modificationDate: ParityClock.pinnedDate], ofItemAtPath: a.path)
            let mtime = (try fm.attributesOfItem(atPath: a.path)[.modificationDate] as? Date)?.timeIntervalSince1970 ?? -1
            receipt["mtime_epoch"] = Int(mtime)

            // 8. Hard link and symlink.
            let hard = dir.appendingPathComponent("hard.txt")
            let sym = dir.appendingPathComponent("sym.txt")
            try fm.linkItem(at: a, to: hard)
            try fm.createSymbolicLink(at: sym, withDestinationURL: a)
            receipt["hardlink_text"] = text(hard)
            receipt["symlink_dest"] = (try? fm.destinationOfSymbolicLink(atPath: sym.path)).map { URL(fileURLWithPath: $0).lastPathComponent } ?? "nil"
            let linkCount = (try fm.attributesOfItem(atPath: a.path)[.referenceCount] as? Int) ?? -1
            receipt["hardlink_refcount"] = linkCount

            // 9. fsync / F_FULLFSYNC on an open descriptor.
            let fd = open(a.path, O_RDWR)
            if fd >= 0 {
                receipt["fsync_rc"] = Int(fsync(fd))
                receipt["fullfsync_rc"] = Int(fcntl(fd, F_FULLFSYNC))
                close(fd)
            } else {
                receipt["fsync_rc"] = -1
            }

            // 10. Directory listing is deterministic once sorted.
            receipt["listing"] = try fm.contentsOfDirectory(atPath: dir.path).sorted()
            receipt["error"] = "none"
        } catch {
            receipt["error"] = "\((error as NSError).domain)#\((error as NSError).code)"
        }
        receipt["done"] = "complete"
        return receipt
    }
}

struct FileAtomicScreen: View {
    var body: some View {
        RunnerScreen(
            receiptID: "parity.file.receipt",
            runID: "parity.file.run",
            title: "Run File Ops",
            initial: ["done": "idle"]
        ) { store in
            DispatchQueue.global(qos: .userInitiated).async { store.merge(FileAtomicProbe.run()) }
        }
    }
}

// -------------------------------------------------------------------------------------------------------------- keychain
enum KeychainProbe {
    static let service = "dev.frostline.parity.keychain"
    static let account = "probe"

    static func query(_ extra: [String: Any] = [:]) -> [String: Any] {
        var base: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
        for (key, value) in extra { base[key] = value }
        return base
    }

    static func read() -> (OSStatus, String) {
        var item: CFTypeRef?
        let status = SecItemCopyMatching(query([kSecReturnData as String: true, kSecMatchLimit as String: kSecMatchLimitOne]) as CFDictionary, &item)
        let text = (item as? Data).flatMap { String(data: $0, encoding: .utf8) } ?? "<none>"
        return (status, text)
    }

    static func run() -> [String: Any] {
        var receipt: [String: Any] = [:]
        SecItemDelete(query() as CFDictionary)
        let add = SecItemAdd(query([
            kSecValueData as String: Data("s3cret".utf8),
            kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlock,
        ]) as CFDictionary, nil)
        receipt["add"] = Int(add)
        let duplicate = SecItemAdd(query([kSecValueData as String: Data("dup".utf8)]) as CFDictionary, nil)
        receipt["duplicate_add"] = Int(duplicate)
        let (copyStatus, copyValue) = read()
        receipt["copy"] = Int(copyStatus)
        receipt["copy_value"] = copyValue
        let update = SecItemUpdate(query() as CFDictionary, [kSecValueData as String: Data("s3cret-v2".utf8)] as CFDictionary)
        receipt["update"] = Int(update)
        let (copy2Status, copy2Value) = read()
        receipt["copy_after_update"] = Int(copy2Status)
        receipt["copy_after_update_value"] = copy2Value
        let delete = SecItemDelete(query() as CFDictionary)
        receipt["delete"] = Int(delete)
        let (copy3Status, _) = read()
        receipt["copy_after_delete"] = Int(copy3Status)
        receipt["delete_again"] = Int(SecItemDelete(query() as CFDictionary))
        receipt["done"] = "complete"
        return receipt
    }
}

struct KeychainScreen: View {
    var body: some View {
        RunnerScreen(
            receiptID: "parity.keychain.receipt",
            runID: "parity.keychain.run",
            title: "Run Keychain",
            initial: ["done": "idle"]
        ) { store in
            DispatchQueue.global(qos: .userInitiated).async { store.merge(KeychainProbe.run()) }
        }
    }
}

// ------------------------------------------------------------------------------------------------------------ pasteboard
final class PasteboardVC: ParityBaseVC {
    private let target = UITextField()
    private var baseline = 0
    private var runs = 0

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        target.borderStyle = .roundedRect
        target.placeholder = "Paste target"
        target.accessibilityIdentifier = "parity.pb.target"
        target.translatesAutoresizingMaskIntoConstraints = false
        var configuration = UIPasteControl.Configuration()
        configuration.baseBackgroundColor = .systemBlue
        configuration.displayMode = .iconAndLabel
        configuration.cornerStyle = .capsule
        let paste = UIPasteControl(configuration: configuration)
        paste.target = target
        paste.translatesAutoresizingMaskIntoConstraints = false
        paste.accessibilityIdentifier = "parity.pb.paste_control"
        let run = makeButton("Run Pasteboard", id: "parity.pb.run") { [weak self] in self?.runRoundTrip() }
        let readTarget = makeButton("Read Target", id: "parity.pb.read") { [weak self] in self?.snapshot("read") }
        let row = makeButtonRow([run, readTarget])
        for sub in [target, paste, row] { view.addSubview(sub) }
        NSLayoutConstraint.activate([
            row.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor, constant: 12),
            row.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 12),
            target.topAnchor.constraint(equalTo: row.bottomAnchor, constant: 12),
            target.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 12),
            target.trailingAnchor.constraint(equalTo: view.trailingAnchor, constant: -12),
            paste.topAnchor.constraint(equalTo: target.bottomAnchor, constant: 12),
            paste.leadingAnchor.constraint(equalTo: target.leadingAnchor),
        ])
    }

    private func pngData() -> Data? {
        let size = CGSize(width: 8, height: 8)
        let format = UIGraphicsImageRendererFormat.default()
        format.scale = 1
        let renderer = UIGraphicsImageRenderer(size: size, format: format)
        let image = renderer.image { context in
            UIColor(red: 1, green: 0, blue: 0.5, alpha: 1).setFill()
            context.fill(CGRect(origin: .zero, size: size))
        }
        return image.pngData()
    }

    private func runRoundTrip() {
        runs += 1
        let board = UIPasteboard.general
        let start = board.changeCount
        let sentinel = "frostline-paste-\(ParityClock.seed)"
        board.string = sentinel
        var receipt: [String: Any] = [
            "run": runs,
            "string_rt": board.string ?? "<nil>",
            "has_strings": board.hasStrings,
            "change_count_delta": board.changeCount - start,
        ]
        board.url = URL(string: "http://127.0.0.1/pasteboard")
        receipt["url_rt"] = board.url?.absoluteString ?? "<nil>"
        receipt["has_urls"] = board.hasURLs
        if let data = pngData(), let image = UIImage(data: data) {
            board.image = image
            let back = board.image
            receipt["image_rt_w"] = Int(back?.size.width ?? -1)
            receipt["image_rt_h"] = Int(back?.size.height ?? -1)
            receipt["has_images"] = board.hasImages
        }
        // Restore the plain string so UIPasteControl pastes deterministic text afterwards.
        board.items = [["public.utf8-plain-text": sentinel]]
        receipt["multi_item_string"] = board.string ?? "<nil>"
        receipt["item_count"] = board.numberOfItems
        let named = UIPasteboard(name: UIPasteboard.Name("dev.frostline.parity.named"), create: true)
        named?.string = "named-\(ParityClock.seed)"
        receipt["named_rt"] = named?.string ?? "<nil>"
        UIPasteboard.remove(withName: UIPasteboard.Name("dev.frostline.parity.named"))
        baseline = board.changeCount
        publish(receipt.merging(["reason": "run", "sentinel": sentinel, "done": "complete"]) { $1 })
    }

    private func snapshot(_ reason: String) {
        publish(["reason": reason, "target_text": target.text ?? "", "target_focus": target.isFirstResponder])
    }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        publish(["reason": "appear", "done": "idle", "target_text": ""])
    }
}

struct PasteboardScreen: View {
    var body: some View {
        ParityUIKitScreen(receiptID: "parity.pb.receipt") { store in PasteboardVC(store: store) }
    }
}

// ------------------------------------------------------------------------------------------------------------- deep-link
struct DeepLinkScreen: View {
    @StateObject private var store = ParityReceiptStore()
    @ObservedObject private var center = ParityDeepLinkCenter.shared
    @State private var openResult = "none"
    @State private var opens = 0

    private func targetURL() -> URL? {
        URL(string: "paritylab://probe/echo?a=1&b=two&seed=\(ParityClock.seed)")
    }

    var body: some View {
        ParityReceiptScaffold(receiptID: "parity.link.receipt", store: store) {
            VStack(spacing: 14) {
                Button("Open Self URL") { open() }
                    .buttonStyle(.borderedProminent)
                    .accessibilityIdentifier("parity.link.open")
                Button("Clear") {
                    center.clear()
                    openResult = "none"
                    opens = 0
                    publish("clear")
                }
                .buttonStyle(.bordered)
                .accessibilityIdentifier("parity.link.clear")
                Spacer()
            }
            .padding(20)
        }
        .onAppear {
            center.clear()
            store.reset(["received": 0, "open_result": "none", "last_host": "", "last_path": "", "reason": "appear"])
        }
        .onChange(of: center.events.count) { _, _ in publish("event") }
    }

    private func open() {
        guard let url = targetURL() else { return }
        opens += 1
        UIApplication.shared.open(url, options: [:]) { success in
            openResult = success ? "ok" : "refused"
            publish("open_completion")
        }
    }

    private func publish(_ reason: String) {
        let last = center.events.last
        store.merge([
            "reason": reason,
            "opens": opens,
            "open_result": openResult,
            "received": center.events.count,
            "last_scheme": last?["scheme"] as? String ?? "",
            "last_host": last?["host"] as? String ?? "",
            "last_path": last?["path"] as? String ?? "",
            "last_query": last?["query"] as? [String: String] ?? [:],
            "last_source": last?["source"] as? String ?? "",
        ])
    }
}
