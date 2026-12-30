import CoreData
import UIKit

/// The view of Main.storyboard. Page is made from Model.xcdatamodeld, and the pages are kept in memory.
final class PagesController: UIViewController {
    @IBOutlet private var count: UILabel!
    private let container = NSPersistentContainer(name: "Model")

    override func viewDidLoad() {
        super.viewDidLoad()
        container.persistentStoreDescriptions = [NSPersistentStoreDescription(url: URL(filePath: "/dev/null"))]
        container.loadPersistentStores { _, error in
            if let error { fatalError("the pages cannot be opened: \(error)") }
        }
        show()
    }

    @IBAction private func keep(_ sender: UIButton) {
        let page = Page(context: container.viewContext)
        page.date = .now
        page.number = Int64(kept)
        show()
    }

    private var kept: Int { (try? container.viewContext.count(for: Page.fetchRequest())) ?? 0 }

    private func show() { count.text = "\(kept) pages kept" }
}
