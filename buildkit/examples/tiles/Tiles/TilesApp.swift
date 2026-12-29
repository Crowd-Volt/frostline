import Intents
import Lenses
import SceneKit
import SwiftUI

@main
struct TilesApp: App {
    var body: some Scene { WindowGroup { Tiles() } }
}

/// One tile for each kind of file that has a compiler of its own.
struct Tiles: View {
    @State private var numbers = "counting"
    @AppStorage("lastBrew") private var lastBrew = "nothing yet"

    var body: some View {
        ScrollView {
            LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible())], spacing: 12) {
                tile("Metal") { SeaView() }
                tile("Colour effect") { stripes.colorEffect(ShaderLibrary.tint(.color(.orange), .float(0.5))) }
                tile("Checks") { stripes.colorEffect(ShaderLibrary.checks(.float(16))) }
                tile("Distortion") { stripes.distortionEffect(ShaderLibrary.wave(.float(8), .float(6)), maxSampleOffset: CGSize(width: 0, height: 6)) }
                tile("Layer effect") { Text("Smear").font(.largeTitle.bold()).frame(maxWidth: .infinity, maxHeight: .infinity).background(.yellow).layerEffect(ShaderLibrary.smear(.float(9)), maxSampleOffset: CGSize(width: 9, height: 0)) }
                tile("Core Image") { lens }
                tile("SceneKit") { SceneView(scene: SCNScene(named: "art.scnassets/house.dae"), options: [.autoenablesDefaultLighting]) }
                tile("Core ML") { VStack { Text("3 x 14 + 1 = \(Numbers.tripled(14))"); Text("7 / 2 = \(Numbers.halved(7))") } }
                tile("Intent") { Text(tea) }
                tile("App Intent") { VStack { Text("Last brew"); Text(lastBrew).accessibilityIdentifier("lastBrew") } }
            }.padding()
            Text(numbers).font(.caption.monospaced()).accessibilityIdentifier("numbers")
        }
        .task { numbers = "\(Numbers.write()) kernels in Documents/numbers.json" }
    }

    var stripes: some View { LinearGradient(colors: [.red, .green, .blue], startPoint: .topLeading, endPoint: .bottomTrailing) }

    var lens: some View {
        let image = (try? Lenses.warm(Numbers.picture(), by: 0.25)).flatMap { $0 }.flatMap { CIContext().createCGImage($0, from: $0.extent) }
        return Group { if let image { Image(decorative: image, scale: 1).resizable() } else { Text("no picture") } }
    }

    /// A class that the build made from Tea.intentdefinition
    var tea: String {
        let order = OrderTeaIntent()
        order.leaf = .oolong; order.cups = 2; order.name = "Ada"
        return "\(order.cups ?? 0) cups of leaf \(order.leaf.rawValue) for \(order.name ?? "-")"
    }

    func tile(_ title: String, @ViewBuilder _ content: () -> some View) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(.headline)
            content().frame(maxWidth: .infinity).frame(height: 96).background(.quaternary).clipShape(RoundedRectangle(cornerRadius: 12))
        }
    }
}
