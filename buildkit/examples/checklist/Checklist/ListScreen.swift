import Rules
import SwiftUI

struct ListScreen: View {
    @Binding var list: ShoppingList
    @State private var refused = ""

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text(title(for: list))
                .font(.largeTitle)
                .accessibilityIdentifier("title")
            ForEach(list.lines, id: \.self) { line in
                Button {
                    list.toggle(line)
                } label: {
                    Label(line, systemImage: list.isDone(line) ? "checkmark.circle.fill" : "circle")
                }
                .accessibilityIdentifier(line)
                .accessibilityValue(list.isDone(line) ? "done" : "open")
            }
            Button("Add eggs") {
                do {
                    try list.add("Eggs")
                } catch {
                    refused = "Eggs are on the list already"
                }
            }
            Text(refused)
                .foregroundStyle(.red)
            Spacer()
        }
        .padding()
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

func title(for list: ShoppingList) -> String {
    list.open == 0 ? "All done" : "\(list.open) to buy"
}
