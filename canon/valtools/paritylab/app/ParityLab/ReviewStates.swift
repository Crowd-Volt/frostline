// ReviewStates.swift (bet3 review links): one screen with the states a reviewer flips through.
// Success, empty, error, retry and an open sheet, from in-process fixtures only (no network). Reached by the deep link
// paritylab://route/review-states or PARITY_ROUTE=review-states; it is not on the home catalog, so the probes' home is unchanged.
import SwiftUI

/// Bump to change what a reviewer sees between two app revisions.
let reviewStatesRevision = 1

struct ReviewOrder: Identifiable, Equatable {
    let id: Int
    let title: String
    let detail: String
    let total: String
    let status: String
}

enum ReviewFixture: String {
    case success, empty, error
}

enum ReviewLoad: Equatable {
    case idle
    case loading(retry: Bool)
    case loaded([ReviewOrder], retried: Bool)
    case failed
}

let reviewFixtureOrders: [ReviewOrder] = [
    ReviewOrder(id: 1042, title: "Trail running shoes", detail: "Size 42 · Slate", total: "$128.00", status: "Shipped"),
    ReviewOrder(id: 1043, title: "Merino base layer", detail: "Medium · Charcoal", total: "$74.00", status: "Packing"),
    ReviewOrder(id: 1044, title: "Insulated bottle", detail: "750 ml · Moss", total: "$32.00", status: "Delivered"),
    ReviewOrder(id: 1045, title: "Headlamp", detail: "400 lumen", total: "$45.00", status: "Delivered"),
]

struct ReviewStatesScreen: View {
    @State private var load: ReviewLoad = .idle
    @State private var fixture: ReviewFixture = .success
    @State private var open: ReviewOrder?

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 8) {
                fixtureButton("Success", .success)
                fixtureButton("Empty", .empty)
                fixtureButton("Error", .error)
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 10)
            Divider()
            content
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .navigationTitle("Orders")
        .sheet(item: $open) { order in
            ReviewOrderSheet(order: order) { open = nil }
                .presentationDetents([.medium])
        }
        .accessibilityIdentifier("review.screen")
    }

    private func fixtureButton(_ title: String, _ f: ReviewFixture) -> some View {
        Button(title) { start(f, retry: false) }
            .buttonStyle(.bordered)
            .accessibilityIdentifier("review.fixture.\(f.rawValue)")
    }

    private func start(_ f: ReviewFixture, retry: Bool) {
        fixture = f
        load = .loading(retry: retry)
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.35) {
            switch f {
            case .success: load = .loaded(reviewFixtureOrders, retried: retry)
            case .empty: load = .loaded([], retried: retry)
            // The error fixture fails once: its retry succeeds, as a flaky backend would.
            case .error: load = retry ? .loaded(reviewFixtureOrders, retried: true) : .failed
            }
        }
    }

    @ViewBuilder
    private var content: some View {
        switch load {
        case .idle:
            ReviewMessage(symbol: "tray", title: "Orders", detail: "Choose a fixture to load.")
        case .loading(let retry):
            VStack(spacing: 12) {
                ProgressView()
                Text(retry ? "Trying again…" : "Loading orders…").foregroundStyle(.secondary)
            }
            .accessibilityIdentifier("review.loading")
        case .failed:
            VStack(spacing: 14) {
                ReviewMessage(symbol: "wifi.exclamationmark",
                              title: reviewStatesRevision >= 2 ? "We couldn’t reach the store" : "Couldn’t load orders",
                              detail: reviewStatesRevision >= 2 ? "Your orders are safe. Check your connection and try again." : "Something went wrong.")
                Button("Try again") { start(.error, retry: true) }
                    .buttonStyle(.borderedProminent)
                    .accessibilityIdentifier("review.retry")
            }
        case .loaded(let orders, let retried):
            if orders.isEmpty {
                ReviewMessage(symbol: "shippingbox", title: "No orders yet",
                              detail: reviewStatesRevision >= 2 ? "When you place an order, it shows up here." : "Orders you place appear here.")
            } else {
                List {
                    if retried {
                        Label("Loaded after one retry", systemImage: "arrow.clockwise")
                            .foregroundStyle(.secondary)
                            .accessibilityIdentifier("review.retried")
                    }
                    ForEach(orders) { order in
                        Button { open = order } label: { ReviewOrderRow(order: order) }
                            .accessibilityIdentifier("review.order.\(order.id)")
                    }
                }
                .listStyle(.insetGrouped)
            }
        }
    }
}

struct ReviewMessage: View {
    let symbol: String
    let title: String
    let detail: String

    var body: some View {
        VStack(spacing: 8) {
            Image(systemName: symbol).font(.system(size: 34)).foregroundStyle(.secondary)
            Text(title).font(.headline)
            Text(detail).font(.subheadline).foregroundStyle(.secondary).multilineTextAlignment(.center)
        }
        .padding(32)
    }
}

struct ReviewOrderRow: View {
    let order: ReviewOrder

    var body: some View {
        HStack {
            VStack(alignment: .leading, spacing: 2) {
                Text(order.title).foregroundStyle(.primary)
                Text("#\(order.id) · \(order.detail)").font(.caption).foregroundStyle(.secondary)
            }
            Spacer()
            VStack(alignment: .trailing, spacing: 2) {
                Text(order.total).foregroundStyle(.primary)
                Text(order.status).font(.caption)
                    .foregroundStyle(reviewStatesRevision >= 2 && order.status == "Shipped" ? Color.blue : Color.secondary)
            }
        }
    }
}

struct ReviewOrderSheet: View {
    let order: ReviewOrder
    let done: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text("Order #\(order.id)").font(.headline)
                Spacer()
                Button("Done", action: done).accessibilityIdentifier("review.sheet.done")
            }
            Text(order.title).font(.title3)
            Text(order.detail).foregroundStyle(.secondary)
            Divider()
            HStack { Text("Status"); Spacer(); Text(order.status) }
            HStack { Text("Total"); Spacer(); Text(order.total).bold() }
            Spacer()
        }
        .padding(20)
        .accessibilityIdentifier("review.sheet")
    }
}
