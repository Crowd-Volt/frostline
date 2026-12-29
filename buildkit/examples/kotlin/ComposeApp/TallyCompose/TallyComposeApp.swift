import Screen
import SwiftUI

@main
struct TallyComposeApp: App {
    var body: some Scene {
        WindowGroup {
            ScreenView().ignoresSafeArea()
        }
    }
}

struct ScreenView: UIViewControllerRepresentable {
    func makeUIViewController(context: Context) -> UIViewController {
        ScreenControllerKt.screenController()
    }

    func updateUIViewController(_ controller: UIViewController, context: Context) {}
}
