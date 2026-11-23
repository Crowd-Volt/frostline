// Wave3P1System.swift (ParityLab Wave 3 P1): bg-task-window, notif-remote-sim, location-sim, local-auth-biometry,
// keychain-groups-extension. System services an app reaches from its first screen. Each probe records what the platform
// answered (status codes, error domain#code, counters) and asserts only invariants a correct iOS satisfies.
import BackgroundTasks
import CoreLocation
import LocalAuthentication
import Security
import SwiftUI
import UIKit
import UserNotifications

// ------------------------------------------------------------------------------------------------------ bg-task-window
/// Bounded protected write while the app goes to the background. The write runs inside a UIApplication background task,
/// is journaled to disk after every chunk, and the receipt is read AFTER a kill and relaunch, so the probe does not
/// depend on activating a backgrounded app.
final class BGTaskModel: P1Model {
    static let chunks = 8
    static let chunkBytes = 8192
    static let journal = P1.documents().appendingPathComponent("parity-bgtask-journal.bin")
    static let logFile = P1.documents().appendingPathComponent("parity-bgtask-log.json")

    private var taskID: UIBackgroundTaskIdentifier = .invalid
    private var order: [String] = []
    private var expired = 0
    private var endCalls = 0
    private var remainingFinite = false
    private var remainingSamples: [String] = []
    private var started = false
    private var observer: NSObjectProtocol?

    func enter() {
        var fields: [String: Any] = ["began": false, "persisted_present": false, "register_ok": ParityP1Hub.shared.bgTaskRegisterOK]
        if let data = try? Data(contentsOf: Self.logFile),
           let saved = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] {
            fields["persisted_present"] = true
            fields["persisted_order"] = (saved["order"] as? [String] ?? []).joined(separator: ">")
            fields["persisted_bytes"] = saved["bytes"] as? Int ?? -1
            fields["persisted_end_calls"] = saved["end_calls"] as? Int ?? -1
            fields["persisted_expired"] = saved["expired"] as? Int ?? -1
            fields["persisted_remaining_finite"] = saved["remaining_finite"] as? Bool ?? false
            fields["persisted_remaining_samples"] = saved["remaining_samples"] as? String ?? ""
            let attrs = try? FileManager.default.attributesOfItem(atPath: Self.journal.path)
            fields["persisted_file_size"] = (attrs?[.size] as? NSNumber)?.intValue ?? -1
            fields["persisted_protection"] = (attrs?[.protectionKey] as? FileProtectionType)?.rawValue ?? "none"
        }
        replace(fields)
    }

    func submit() {
        func attempt(_ request: BGTaskRequest) -> String {
            do { try BGTaskScheduler.shared.submit(request); return "none" } catch { return P1.errorString(error) }
        }
        let refresh = BGAppRefreshTaskRequest(identifier: ParityP1Hub.refreshTaskID)
        refresh.earliestBeginDate = Date(timeIntervalSince1970: ParityClock.fixedEpoch + 3600)
        let processing = BGProcessingTaskRequest(identifier: ParityP1Hub.processingTaskID)
        processing.requiresNetworkConnectivity = false
        processing.requiresExternalPower = false
        set([
            "refresh_submit_error": attempt(refresh),
            "processing_submit_error": attempt(processing),
            "unknown_id_submit_error": attempt(BGAppRefreshTaskRequest(identifier: "dev.frostline.parity.lab.unregistered")),
            "permitted_ids": 2,
            "register_ok": ParityP1Hub.shared.bgTaskRegisterOK,
        ])
    }

    func begin() {
        try? FileManager.default.removeItem(at: Self.journal)
        try? FileManager.default.removeItem(at: Self.logFile)
        FileManager.default.createFile(atPath: Self.journal.path, contents: Data(), attributes: [.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication])
        order = ["begin"]
        expired = 0
        endCalls = 0
        started = false
        taskID = UIApplication.shared.beginBackgroundTask(withName: "parity-journal") { [weak self] in
            guard let self = self else { return }
            self.expired += 1
            self.order.append("expired")
            self.end()
        }
        observer = NotificationCenter.default.addObserver(forName: UIApplication.didEnterBackgroundNotification, object: nil, queue: .main) { [weak self] _ in
            self?.backgrounded()
        }
        persist()
        set([
            "began": true,
            "task_valid": taskID != .invalid,
            "fg_remaining_unlimited": UIApplication.shared.backgroundTimeRemaining == Double.greatestFiniteMagnitude,
            "app_state": parityStateName(UIApplication.shared.applicationState),
        ])
    }

    private func backgrounded() {
        guard !started else { return }
        started = true
        order.append("did_enter_background")
        sampleRemaining()
        persist()
        DispatchQueue.global(qos: .utility).async { [weak self] in
            for index in 1...Self.chunks {
                let chunk = Data(repeating: UInt8(truncatingIfNeeded: index &* 17), count: Self.chunkBytes)
                if let handle = try? FileHandle(forWritingTo: Self.journal) {
                    handle.seekToEndOfFile()
                    handle.write(chunk)
                    try? handle.synchronize()
                    try? handle.close()
                }
                DispatchQueue.main.async { self?.order.append("chunk\(index)"); self?.sampleRemaining(); self?.persist() }
                Thread.sleep(forTimeInterval: 0.25)
            }
            DispatchQueue.main.async {
                self?.order.append("write_done")
                self?.end()
            }
        }
    }

    /// `backgroundTimeRemaining` right at didEnterBackground can still read unlimited while the system applies the limit a moment
    /// later, so the receipt keeps every sample (whole seconds, "max" for unlimited) and `remaining_finite` is true if any is finite.
    private func sampleRemaining() {
        let remaining = UIApplication.shared.backgroundTimeRemaining
        let unlimited = remaining >= Double.greatestFiniteMagnitude
        remainingSamples.append(unlimited ? "max" : String(Int(remaining.rounded())))
        if !unlimited { remainingFinite = true }
    }

    private func end() {
        guard taskID != .invalid else { return }
        UIApplication.shared.endBackgroundTask(taskID)
        taskID = .invalid
        endCalls += 1
        order.append("end")
        persist()
    }

    private func persist() {
        let attrs = try? FileManager.default.attributesOfItem(atPath: Self.journal.path)
        let size = (attrs?[.size] as? NSNumber)?.intValue ?? 0
        let saved: [String: Any] = ["order": order, "bytes": size, "end_calls": endCalls, "expired": expired, "remaining_finite": remainingFinite, "remaining_samples": remainingSamples.joined(separator: ",")]
        if let data = try? JSONSerialization.data(withJSONObject: saved, options: [.sortedKeys]) { try? data.write(to: Self.logFile, options: .atomic) }
    }
}

struct BGTaskScreen: View {
    @StateObject private var model = BGTaskModel()
    var body: some View {
        P1Scaffold(receiptID: "parity.bgtask.receipt", model: model) {
            VStack(spacing: 14) {
                p1Button("Submit BGTask requests", "parity.bgtask.submit") { model.submit() }
                p1Button("Begin bounded write", "parity.bgtask.begin", prominent: true) { model.begin() }
                Spacer()
            }.padding(20)
        }
        .onAppear { model.enter() }
    }
}

// ------------------------------------------------------------------------------------------------------ notif-remote-sim
/// Remote-notification payload path without Apple Push: registration outcome, the wake handler with a synthesized payload
/// (`content-available`) through the real UIApplicationDelegate method, badge and category. A payload pushed from the
/// host (`simctl push`) lands in the same hook and is counted separately as `external_wake_count`.
final class NotifRemoteModel: P1Model {
    private var simulated = 0
    private var handlerResult = "none"
    private var handlerCalls = 0

    func setup() {
        ParityP1Hub.shared.onChange = { [weak self] in self?.refresh() }
        let accept = UNNotificationAction(identifier: "parity.remote.accept", title: "Accept", options: [])
        let category = UNNotificationCategory(identifier: "parity.remote.category", actions: [accept], intentIdentifiers: [], options: [])
        UNUserNotificationCenter.current().setNotificationCategories([category])
        UNUserNotificationCenter.current().getNotificationCategories { categories in
            self.set(["category_registered": categories.contains { $0.identifier == "parity.remote.category" }])
        }
        replace(["auth": "unknown", "register_requested": false, "simulated_wakes": 0, "handler_calls": 0, "external_wake_count": 0])
        refresh()
    }

    func refresh() {
        let hub = ParityP1Hub.shared
        set([
            "wake_count": hub.remoteWakeCount,
            "simulated_wakes": simulated,
            "external_wake_count": hub.remoteWakeCount - simulated,
            "handler_calls": handlerCalls,
            "handler_result": handlerResult,
            "token_length": hub.remoteTokenLength,
            "register_error": hub.remoteRegisterError,
        ])
    }

    func authorize() {
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .badge, .sound]) { granted, error in
            self.set(["auth": granted ? "granted" : "denied", "auth_error": P1.errorString(error)])
        }
    }

    func register() {
        set(["register_requested": true])
        UIApplication.shared.registerForRemoteNotifications()
        P1.after(2.0) { self.refresh() }
    }

    func simulatePayload() {
        let payload: [AnyHashable: Any] = ["aps": ["content-available": 1, "badge": 3], "parity_id": "remote-sim-1"]
        guard let delegate = UIApplication.shared.delegate else { set(["error": "no_delegate"]); return }
        simulated += 1
        delegate.application?(UIApplication.shared, didReceiveRemoteNotification: payload) { [weak self] result in
            guard let self = self else { return }
            self.handlerCalls += 1
            switch result {
            case .newData: self.handlerResult = "newData"
            case .noData: self.handlerResult = "noData"
            case .failed: self.handlerResult = "failed"
            @unknown default: self.handlerResult = "unknown"
            }
            self.refresh()
        }
        refresh()
    }

    func setBadge() {
        UNUserNotificationCenter.current().setBadgeCount(3) { error in
            self.set(["badge_error": P1.errorString(error)])
        }
    }
}

struct NotifRemoteScreen: View {
    @StateObject private var model = NotifRemoteModel()
    var body: some View {
        P1Scaffold(receiptID: "parity.notifremote.receipt", model: model) {
            VStack(spacing: 12) {
                p1Button("Request authorization", "parity.notifremote.auth", prominent: true) { model.authorize() }
                p1Button("Register for remote notifications", "parity.notifremote.register") { model.register() }
                p1Button("Deliver simulated payload", "parity.notifremote.simulate") { model.simulatePayload() }
                p1Button("Set badge 3", "parity.notifremote.badge") { model.setBadge() }
                Spacer()
            }.padding(20)
        }
        .onAppear { model.once { model.setup() } }
    }
}

// ------------------------------------------------------------------------------------------------------ location-sim
final class LocationModel: P1Model, CLLocationManagerDelegate {
    private let manager = CLLocationManager()
    private var authLog: [String] = []
    private var updates = 0
    private var failures: [String] = []
    private var regionEvents: [String] = []
    private var coordinates: [String] = []

    static func name(_ status: CLAuthorizationStatus) -> String {
        switch status {
        case .notDetermined: return "notDetermined"
        case .restricted: return "restricted"
        case .denied: return "denied"
        case .authorizedAlways: return "authorizedAlways"
        case .authorizedWhenInUse: return "authorizedWhenInUse"
        @unknown default: return "unknown"
        }
    }

    func setup() {
        manager.delegate = self
        manager.desiredAccuracy = kCLLocationAccuracyHundredMeters
        authLog = [Self.name(manager.authorizationStatus)]
        publish()
    }

    private func publish() {
        set([
            "auth_status": Self.name(manager.authorizationStatus),
            "auth_log": authLog.joined(separator: ">"),
            "location_services_enabled": CLLocationManager.locationServicesEnabled(),
            "updates": updates,
            "failures": failures.joined(separator: ","),
            "region_events": regionEvents.joined(separator: ","),
            "coordinates": coordinates.joined(separator: ";"),
            "region_monitoring_available": CLLocationManager.isMonitoringAvailable(for: CLCircularRegion.self),
            "significant_available": CLLocationManager.significantLocationChangeMonitoringAvailable(),
            "accuracy_authorization": manager.accuracyAuthorization == .fullAccuracy ? "full" : "reduced",
            "once_resolved": updates > 0 || !failures.isEmpty,
        ])
    }

    func requestWhenInUse() { manager.requestWhenInUseAuthorization(); P1.after(1.0) { self.publish() } }
    func requestAlways() { manager.requestAlwaysAuthorization(); P1.after(1.0) { self.publish() } }
    func requestOnce() { manager.requestLocation() }
    func startRegion() {
        let region = CLCircularRegion(center: CLLocationCoordinate2D(latitude: 37.3349, longitude: -122.0090), radius: 100, identifier: "parity.region")
        region.notifyOnEntry = true
        region.notifyOnExit = true
        manager.startMonitoring(for: region)
        manager.startMonitoringSignificantLocationChanges()
        publish()
    }

    func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        authLog.append(Self.name(manager.authorizationStatus))
        publish()
    }

    func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        updates += locations.count
        for location in locations {
            coordinates.append(String(format: "%.4f,%.4f", location.coordinate.latitude, location.coordinate.longitude))
        }
        publish()
    }

    func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {
        failures.append(P1.errorString(error))
        publish()
    }

    func locationManager(_ manager: CLLocationManager, didEnterRegion region: CLRegion) { regionEvents.append("enter:\(region.identifier)"); publish() }
    func locationManager(_ manager: CLLocationManager, didExitRegion region: CLRegion) { regionEvents.append("exit:\(region.identifier)"); publish() }
    func locationManager(_ manager: CLLocationManager, monitoringDidFailFor region: CLRegion?, withError error: Error) {
        failures.append("region:" + P1.errorString(error))
        publish()
    }
}

struct LocationSimScreen: View {
    @StateObject private var model = LocationModel()
    var body: some View {
        P1Scaffold(receiptID: "parity.locsim.receipt", model: model) {
            VStack(spacing: 12) {
                p1Button("Request when in use", "parity.locsim.auth", prominent: true) { model.requestWhenInUse() }
                p1Button("Request one location", "parity.locsim.once") { model.requestOnce() }
                p1Button("Request always", "parity.locsim.always") { model.requestAlways() }
                p1Button("Monitor region and significant change", "parity.locsim.region") { model.startRegion() }
                Spacer()
            }.padding(20)
        }
        .onAppear { model.once { model.setup() } }
    }
}

// ------------------------------------------------------------------------------------------------------ local-auth-biometry
/// LocalAuthentication and a biometry-ACL keychain item with no UI allowed: the receipt records what the platform answers
/// when no biometry is enrolled (the usual simulator state) and that the call returns instead of hanging.
final class LocalAuthModel: P1Model {
    private var evaluateDone = false

    func setup() { replace(["checked": false, "evaluate_called": false]) }

    func check() {
        let context = LAContext()
        var biometryError: NSError?
        let canBiometry = context.canEvaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, error: &biometryError)
        let passcodeContext = LAContext()
        var passcodeError: NSError?
        let canPasscode = passcodeContext.canEvaluatePolicy(.deviceOwnerAuthentication, error: &passcodeError)
        set([
            "checked": true,
            "can_biometry": canBiometry,
            "biometry_error_code": biometryError?.code ?? 0,
            "biometry_type": context.biometryType.rawValue,
            "can_passcode": canPasscode,
            "passcode_error_code": passcodeError?.code ?? 0,
            "error_domain": biometryError?.domain ?? "none",
            "policy_result_consistent": canBiometry == (biometryError == nil),
        ])
    }

    func evaluate() {
        let context = LAContext()
        context.localizedFallbackTitle = "Use Passcode"
        evaluateDone = false
        set(["evaluate_called": true, "evaluate_result": "pending"])
        context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: "ParityLab probe") { success, error in
            self.evaluateDone = true
            self.set(["evaluate_result": success ? "success" : "failure", "evaluate_error_code": (error as NSError?)?.code ?? 0])
        }
        P1.after(6.0) {
            if !self.evaluateDone {
                self.set(["evaluate_timeout": true])
                context.invalidate()
            }
        }
    }

    func keychain() {
        let service = "dev.frostline.parity.localauth"
        let base: [String: Any] = [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service, kSecAttrAccount as String: "item"]
        SecItemDelete(base as CFDictionary)
        var cfError: Unmanaged<CFError>?
        let access = SecAccessControlCreateWithFlags(nil, kSecAttrAccessibleWhenPasscodeSetThisDeviceOnly, .biometryAny, &cfError)
        var addStatus: OSStatus = -1
        var readStatus: OSStatus = -1
        let acl = access != nil
        if let access = access {
            let noUI = LAContext()
            noUI.interactionNotAllowed = true
            var add = base
            add[kSecAttrAccessControl as String] = access
            add[kSecValueData as String] = Data("frostline-biometry".utf8)
            add[kSecUseAuthenticationContext as String] = noUI
            addStatus = SecItemAdd(add as CFDictionary, nil)
            var read = base
            read[kSecReturnData as String] = true
            read[kSecUseAuthenticationContext as String] = noUI
            var out: CFTypeRef?
            readStatus = SecItemCopyMatching(read as CFDictionary, &out)
        }
        SecItemDelete(base as CFDictionary)
        set(["acl_created": acl, "keychain_add_status": Int(addStatus), "keychain_read_status": Int(readStatus), "item_readable": readStatus == errSecSuccess])
    }
}

struct LocalAuthScreen: View {
    @StateObject private var model = LocalAuthModel()
    var body: some View {
        P1Scaffold(receiptID: "parity.localauth.receipt", model: model) {
            VStack(spacing: 12) {
                p1Button("Check policies", "parity.localauth.check", prominent: true) { model.check() }
                p1Button("Evaluate with passcode fallback", "parity.localauth.evaluate") { model.evaluate() }
                p1Button("Biometry ACL keychain item", "parity.localauth.keychain") { model.keychain() }
                Spacer()
            }.padding(20)
        }
        .onAppear { model.once { model.setup() } }
    }
}

// ------------------------------------------------------------------------------------------------------ keychain-groups-extension
/// App-group UserDefaults suite, app-group container and keychain access-group behaviour in the app itself. A value is
/// written, the flow kills and relaunches the app, and the receipt reads it back. There is no app-extension target in this
/// fixture, so `extension_present` is false by construction and the extension-visible half is reported, not asserted.
final class KeyGroupsModel: P1Model {
    static let suite = "group.dev.frostline.parity.lab"
    static let service = "dev.frostline.parity.keygroups"
    static let value = "frostline-group-20261121"

    func setup() {
        replace(["extension_present": false, "wrote": false])
        readBack(prefix: "start")
    }

    private func query(_ extra: [String: Any] = [:]) -> [String: Any] {
        var q: [String: Any] = [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: Self.service, kSecAttrAccount as String: "shared"]
        for (key, value) in extra { q[key] = value }
        return q
    }

    func write() {
        let suite = UserDefaults(suiteName: Self.suite)
        suite?.set(Self.value, forKey: "token")
        suite?.synchronize()
        SecItemDelete(query() as CFDictionary)
        let addStatus = SecItemAdd(query([kSecValueData as String: Data(Self.value.utf8), kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlock]) as CFDictionary, nil)
        var attrs: CFTypeRef?
        let attrStatus = SecItemCopyMatching(query([kSecReturnAttributes as String: true]) as CFDictionary, &attrs)
        let assigned = ((attrs as? [String: Any])?[kSecAttrAccessGroup as String] as? String) ?? "none"
        SecItemDelete(query([kSecAttrAccessGroup as String: Self.suite]) as CFDictionary)
        let explicit = SecItemAdd(query([kSecAttrAccessGroup as String: Self.suite, kSecValueData as String: Data("x".utf8)]) as CFDictionary, nil)
        SecItemDelete(query([kSecAttrAccessGroup as String: Self.suite]) as CFDictionary)
        set([
            "wrote": true,
            "suite_nonnil": suite != nil,
            "keychain_add_status": Int(addStatus),
            "keychain_attr_status": Int(attrStatus),
            "assigned_group_has_bundle_id": assigned.hasSuffix("dev.frostline.parity.lab"),
            "explicit_group_status": Int(explicit),
        ])
        readBack(prefix: "after_write")
    }

    func readBack(prefix: String) {
        let suite = UserDefaults(suiteName: Self.suite)
        var out: CFTypeRef?
        let status = SecItemCopyMatching(query([kSecReturnData as String: true]) as CFDictionary, &out)
        let value = (out as? Data).flatMap { String(data: $0, encoding: .utf8) } ?? ""
        let container = FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: Self.suite)
        set([
            "\(prefix)_suite_value": suite?.string(forKey: "token") ?? "",
            "\(prefix)_keychain_status": Int(status),
            "\(prefix)_keychain_value": value,
            "group_container_present": container != nil,
        ])
    }

    func readNow() { readBack(prefix: "read") }
}

struct KeyGroupsScreen: View {
    @StateObject private var model = KeyGroupsModel()
    var body: some View {
        P1Scaffold(receiptID: "parity.keygroups.receipt", model: model) {
            VStack(spacing: 12) {
                p1Button("Write suite and keychain value", "parity.keygroups.write", prominent: true) { model.write() }
                p1Button("Read back", "parity.keygroups.read") { model.readNow() }
                Spacer()
            }.padding(20)
        }
        .onAppear { model.once { model.setup() } }
    }
}
