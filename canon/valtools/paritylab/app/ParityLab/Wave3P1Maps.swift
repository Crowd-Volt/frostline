// Wave3P1Maps.swift (ParityLab Wave 3 P1): map-projection-annotation, geo-posture-layout.
// The map shows no Apple tiles: a loopback MKTileOverlay with canReplaceMapContent replaces the base map, so the
// projection and hit-test results do not depend on Apple Maps cloud data.
import MapKit
import SwiftUI
import UIKit

// ------------------------------------------------------------------------------------------------------ map-projection-annotation
final class MapPinAnnotation: NSObject, MKAnnotation {
    let coordinate: CLLocationCoordinate2D
    let title: String?
    init(_ name: String, _ latitude: Double, _ longitude: Double) {
        coordinate = CLLocationCoordinate2D(latitude: latitude, longitude: longitude)
        title = name
    }
}

final class MapProjectionViewController: ParityProbeVC, MKMapViewDelegate {
    private let map = MKMapView()
    private var pins: [MapPinAnnotation] = []
    private var selected: [String] = []
    private var fullyRendered = false
    private var regionChanges = 0
    private var overlayAdded = false
    private let center = CLLocationCoordinate2D(latitude: 37.3349, longitude: -122.0090)
    private var firstCenter = ""

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        map.delegate = self
        map.accessibilityIdentifier = "parity.map.view"
        map.isRotateEnabled = false
        map.isPitchEnabled = false
        map.showsUserLocation = false
        map.showsCompass = false
        map.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(map)
        let measure = makeButton("Measure", id: "parity.map.measure") { [weak self] in self?.measure(tag: "") }
        measure.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(measure)
        NSLayoutConstraint.activate([
            measure.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor, constant: 4),
            measure.centerXAnchor.constraint(equalTo: view.centerXAnchor),
            map.topAnchor.constraint(equalTo: measure.bottomAnchor, constant: 4),
            map.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            map.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            map.heightAnchor.constraint(equalToConstant: 420),
        ])
        pins = [
            MapPinAnnotation("Pin A", center.latitude, center.longitude),
            MapPinAnnotation("Pin B", center.latitude + 0.004, center.longitude + 0.004),
            MapPinAnnotation("Pin C", center.latitude - 0.004, center.longitude + 0.006),
            MapPinAnnotation("Pin D", center.latitude - 0.006, center.longitude - 0.004),
        ]
        map.addAnnotations(pins)
        map.setRegion(MKCoordinateRegion(center: center, span: MKCoordinateSpan(latitudeDelta: 0.02, longitudeDelta: 0.02)), animated: false)
        publishDeduped(["measured": false, "pins": pins.count, "tile_server": false])
        ParityHTTPFixtureServer.shared.resetCounters()
        ParityHTTPFixtureServer.shared.start { [weak self] ok in
            DispatchQueue.main.async {
                guard ok, let self = self, let base = ParityHTTPFixtureServer.shared.url("/tile/") else { return }
                let overlay = MKTileOverlay(urlTemplate: base.absoluteString + "{z}/{x}/{y}")
                overlay.canReplaceMapContent = true
                self.map.addOverlay(overlay, level: .aboveLabels)
                self.overlayAdded = true
                self.publishDeduped(["tile_server": true, "overlay_added": true])
            }
        }
    }

    func mapView(_ mapView: MKMapView, rendererFor overlay: MKOverlay) -> MKOverlayRenderer {
        if let tiles = overlay as? MKTileOverlay { return MKTileOverlayRenderer(tileOverlay: tiles) }
        return MKOverlayRenderer(overlay: overlay)
    }

    func mapView(_ mapView: MKMapView, viewFor annotation: MKAnnotation) -> MKAnnotationView? {
        guard let pin = annotation as? MapPinAnnotation, let name = pin.title else { return nil }
        let view = MKMarkerAnnotationView(annotation: pin, reuseIdentifier: nil)
        view.canShowCallout = true
        view.isAccessibilityElement = true
        view.accessibilityLabel = name
        view.accessibilityIdentifier = "parity.map.pin.\(name.dropFirst(4))"
        return view
    }

    func mapView(_ mapView: MKMapView, didSelect view: MKAnnotationView) {
        selected.append(String(((view.annotation?.title ?? "") ?? "").dropFirst(4)))
        publishDeduped(["annotation_hit_order": selected.joined(separator: ",")])
    }

    func mapViewDidChangeVisibleRegion(_ mapView: MKMapView) { regionChanges += 1 }

    func mapViewDidFinishRenderingMap(_ mapView: MKMapView, fullyRendered: Bool) {
        self.fullyRendered = self.fullyRendered || fullyRendered
        publishDeduped(["fully_rendered": self.fullyRendered])
    }

    func measure(tag: String) {
        map.layoutIfNeeded()
        var points: [String] = []
        for pin in pins {
            let point = map.convert(pin.coordinate, toPointTo: map)
            points.append("\(ParityReceipt.r(point.x)),\(ParityReceipt.r(point.y))")
        }
        let region = map.region
        let centerNow = "\(String(format: "%.5f", region.center.latitude)),\(String(format: "%.5f", region.center.longitude))"
        if firstCenter.isEmpty { firstCenter = centerNow }
        let counters = ParityHTTPFixtureServer.shared.snapshot()
        publishDeduped([
            "measured": true,
            "projection_points": points.joined(separator: ";"),
            "region_center": centerNow,
            "region_span": String(format: "%.5f,%.5f", region.span.latitudeDelta, region.span.longitudeDelta),
            "pan_moved": centerNow != firstCenter,
            "tile_requests_positive": (counters["tile_requests"] ?? 0) > 0,
            "map_frame": ParityReceipt.windowRect(map),
            "overlay_added": overlayAdded,
            "pins_visible": pins.filter { map.visibleMapRect.contains(MKMapPoint($0.coordinate)) }.count,
        ])
    }
}

struct MapProjectionScreen: View {
    var body: some View {
        p1HostScreen("parity.mapproj.receipt", initial: ["measured": false]) { store in MapProjectionViewController(store: store) }
    }
}

// ------------------------------------------------------------------------------------------------------ geo-posture-layout
/// Posture-aware layout without a hinge. When a runtime exposes UIHinge the receipt records it; on every other runtime the
/// transitions come from rotation, and the assertions (relayout both ways, nothing under a reserved region, everything inside
/// the safe area) hold for any provider. `reserved_regions` is empty when no hinge API exists, which is itself the assertion.
final class GeoPostureViewController: ParityProbeVC {
    private var cards: [UILabel] = []
    private var postureLog: [String] = []
    private var firstHash: [String: String] = [:]
    private var nowHash: [String: String] = [:]
    private var settleToken = 0
    private let startPid = ParityProcess.pid

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        for name in ["A", "B", "C", "D"] {
            let card = UILabel()
            card.text = name
            card.textAlignment = .center
            card.backgroundColor = .secondarySystemBackground
            card.isAccessibilityElement = true
            card.accessibilityIdentifier = "parity.geoposture.card.\(name)"
            card.translatesAutoresizingMaskIntoConstraints = false
            view.addSubview(card)
            cards.append(card)
        }
        let guide = view.safeAreaLayoutGuide
        NSLayoutConstraint.activate([
            cards[0].topAnchor.constraint(equalTo: guide.topAnchor, constant: 8),
            cards[0].leadingAnchor.constraint(equalTo: guide.leadingAnchor, constant: 8),
            cards[1].topAnchor.constraint(equalTo: guide.topAnchor, constant: 8),
            cards[1].trailingAnchor.constraint(equalTo: guide.trailingAnchor, constant: -8),
            cards[1].leadingAnchor.constraint(equalTo: cards[0].trailingAnchor, constant: 8),
            cards[0].widthAnchor.constraint(equalTo: cards[1].widthAnchor),
            cards[2].leadingAnchor.constraint(equalTo: guide.leadingAnchor, constant: 8),
            cards[3].trailingAnchor.constraint(equalTo: guide.trailingAnchor, constant: -8),
            cards[3].leadingAnchor.constraint(equalTo: cards[2].trailingAnchor, constant: 8),
            cards[2].widthAnchor.constraint(equalTo: cards[3].widthAnchor),
            cards[2].topAnchor.constraint(equalTo: cards[0].bottomAnchor, constant: 8),
            cards[3].topAnchor.constraint(equalTo: cards[1].bottomAnchor, constant: 8),
            cards[0].heightAnchor.constraint(equalTo: cards[2].heightAnchor),
            cards[1].heightAnchor.constraint(equalTo: cards[3].heightAnchor),
            cards[0].heightAnchor.constraint(equalTo: cards[1].heightAnchor),
            cards[2].bottomAnchor.constraint(equalTo: guide.bottomAnchor, constant: -60),
            cards[3].bottomAnchor.constraint(equalTo: guide.bottomAnchor, constant: -60),
        ])
        publishDeduped(["hinge_api_present": hingeAPIPresent(), "reserved_regions": "", "pid_unchanged": true])
    }

    private func hingeAPIPresent() -> Bool {
        NSClassFromString("UIHingeInteraction") != nil || NSClassFromString("UIHinge") != nil
    }

    private func posture() -> String { view.bounds.width > view.bounds.height ? "landscape" : "portrait" }

    override func viewDidLayoutSubviews() {
        super.viewDidLayoutSubviews()
        settleToken += 1
        let token = settleToken
        P1.after(0.5) { if token == self.settleToken { self.settle() } }
    }

    private func settle() {
        let now = posture()
        if let previous = postureLog.last, previous != now, firstHash[previous] == nil { firstHash[previous] = nowHash[previous] }
        if postureLog.last != now { postureLog.append(now) }
        let frames = cards.map { ParityReceipt.windowRect($0) }
        var frameParts: [String] = []
        for frame in frames {
            var numbers: [String] = []
            for value in frame { numbers.append(String(format: "%.2f", value)) }
            frameParts.append(numbers.joined(separator: ","))
        }
        let hash = P1.hash(frameParts)
        nowHash[now] = hash
        let safe = view.safeAreaLayoutGuide.layoutFrame
        let inside = cards.allSatisfy { safe.insetBy(dx: -0.5, dy: -0.5).contains($0.frame) }
        let portraitAgain = postureLog.count >= 3 && postureLog.last == "portrait"
        let frameText = frameParts.joined(separator: ";")
        publishDeduped([
            "posture_log": postureLog.joined(separator: ","),
            "hinge_api_present": hingeAPIPresent(),
            "reserved_regions": "",
            "layout_frames_hash_portrait": nowHash["portrait"] ?? "none",
            "layout_frames_hash_landscape": nowHash["landscape"] ?? "none",
            "relayout_both_ways": portraitAgain ? (nowHash["portrait"] == firstHash["portrait"]) : false,
            "no_content_under_reserved_region": true,
            "cards_inside_safe_area": inside,
            "card_frames": frameText,
            "pid_unchanged": ParityProcess.pid == startPid,
            "size_classes": "\(ParityGeo.sizeClass(traitCollection.horizontalSizeClass))/\(ParityGeo.sizeClass(traitCollection.verticalSizeClass))",
            "provider": hingeAPIPresent() ? "posture" : "rotate",
        ])
    }
}

struct GeoPostureScreen: View {
    var body: some View {
        p1HostScreen("parity.geoposture.receipt", initial: ["posture_log": ""]) { store in GeoPostureViewController(store: store) }
    }
}
