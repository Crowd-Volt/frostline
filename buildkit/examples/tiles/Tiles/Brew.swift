import AppIntents
import Foundation

enum Strength: String, AppEnum {
    case mild, strong
    static let typeDisplayRepresentation: TypeDisplayRepresentation = "Strength"
    static let caseDisplayRepresentations: [Strength: DisplayRepresentation] = [.mild: "Mild", .strong: "Strong"]
}

struct Brew: AppIntent {
    static let title: LocalizedStringResource = "Brew tea"
    static let description = IntentDescription("Puts the kettle on.")
    static let openAppWhenRun = true

    @Parameter(title: "Name") var name: String
    @Parameter(title: "Strength") var strength: Strength

    static var parameterSummary: some ParameterSummary { Summary("Brew \(\.$strength) tea for \(\.$name)") }

    func perform() async throws -> some IntentResult & ProvidesDialog {
        UserDefaults.standard.set("\(strength.rawValue) for \(name)", forKey: "lastBrew")
        return .result(dialog: "The kettle is on")
    }
}

struct TileShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(intent: Brew(), phrases: ["Brew tea with \(.applicationName)"], shortTitle: "Brew tea", systemImageName: "cup.and.saucer")
    }
}
