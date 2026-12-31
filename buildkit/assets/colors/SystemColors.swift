// Asks UIKit for every colour with a name of its own, in each look that an asset catalog can hold, and writes the numbers down.
// system_colors.py makes the table of the catalog compiler out of them. That file has the lines that build and start it.
import SwiftUI
import UIKit

// UIColor.h and UIInterface.h, all class properties that are a colour. Those that are a picture on some iOS print no components and are left out.
let names = """
blackColor blueColor brownColor clearColor cyanColor darkGrayColor darkTextColor grayColor greenColor groupTableViewBackgroundColor labelColor lightGrayColor lightTextColor linkColor magentaColor
opaqueSeparatorColor orangeColor placeholderTextColor purpleColor quaternaryLabelColor quaternarySystemFillColor redColor scrollViewTexturedBackgroundColor secondaryLabelColor
secondarySystemBackgroundColor secondarySystemFillColor secondarySystemGroupedBackgroundColor separatorColor systemBackgroundColor systemBlueColor systemBrownColor systemCyanColor systemFillColor
systemGray2Color systemGray3Color systemGray4Color systemGray5Color systemGray6Color systemGrayColor systemGreenColor systemGroupedBackgroundColor systemIndigoColor systemMintColor systemOrangeColor
systemPinkColor systemPurpleColor systemRedColor systemTealColor systemYellowColor tertiaryLabelColor tertiarySystemBackgroundColor tertiarySystemFillColor tertiarySystemGroupedBackgroundColor
tintColor underPageBackgroundColor viewFlipsideBackgroundColor whiteColor yellowColor
""".split { $0 == " " || $0 == "\n" }.map(String.init)

func measured() -> [String] {
    names.flatMap { name -> [String] in
        guard UIColor.responds(to: Selector(name)), let color = UIColor.perform(Selector(name))?.takeUnretainedValue() as? UIColor else { return ["\(name) none"] }
        // The order of a catalog: 0 any, 1 dark, 2 any with high contrast, 3 dark with high contrast.
        return (0..<4).map { look in
            let traits = UITraitCollection { traits in
                traits.userInterfaceStyle = look % 2 == 1 ? .dark : .light
                traits.accessibilityContrast = look > 1 ? .high : .normal
                traits.userInterfaceLevel = .base
                traits.userInterfaceIdiom = .phone
            }
            let one = color.resolvedColor(with: traits).cgColor
            guard one.pattern == nil, let space = one.colorSpace?.name, let parts = one.components else { return "\(name) \(look) pattern" }
            return "\(name) \(look) \(space) " + parts.map { String(Double($0)) }.joined(separator: " ")
        }
    }
}

@main
struct SystemColors: App {
    let lines = ["iOS \(UIDevice.current.systemVersion)"] + measured()

    init() {
        lines.forEach { print("COLOR \($0)") }
        fflush(stdout)
    }

    var body: some Scene {
        WindowGroup {
            ScrollView { Text(lines.joined(separator: "\n")).font(.caption2.monospaced()) }
        }
    }
}
