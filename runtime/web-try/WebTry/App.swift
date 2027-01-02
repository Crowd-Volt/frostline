import SwiftUI
import WebKit

// A shop's page in front, a small one below it, and one that is hidden. No page is made inspectable, and the shop's allows no script but its
// own (Content-Security-Policy). web_try.py asks them.
let shop = """
<!doctype html><html><head><title>Shop</title><meta name="viewport" content="width=device-width">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-try'"></head><body>
<ul><li>tea</li><li>milk</li></ul><input id="name" value="Robin"><input id="secret" type="password" value="correct horse">
<button id="buy" style="font-size:30px">Buy</button>
<script nonce="try">let cart = {items: ["tea", "milk"], total: 7.5}; const ring = {}; ring.me = ring;
console.log("loaded", cart);
document.getElementById("buy").onclick = () => { cart.items.push("bread"); console.warn("bought", cart.items.length); Promise.reject(new Error("no money")); setTimeout(() => missing(), 1); };
</script></body></html>
"""

struct Page: UIViewRepresentable {
  let html: String
  let hidden: Bool
  var times = 0
  func makeUIView(context: Context) -> WKWebView {
    let view = WKWebView()
    view.isHidden = hidden
    view.loadHTMLString(html, baseURL: URL(string: "https://shop.example/"))
    return view
  }
  func updateUIView(_ view: WKWebView, context: Context) {
    if times > 0 { view.loadHTMLString(html, baseURL: URL(string: "https://shop.example/")) }
  }
}

final class Loads: ObservableObject { @Published var times = 0 }

@main struct WebTryApp: App {
  @StateObject var loads = Loads()
  var body: some Scene {
    WindowGroup {
      VStack {
        Button("Load again") { loads.times += 1 }
        Page(html: shop, hidden: false, times: loads.times)
        Page(html: "<title>Help</title><p>Call us", hidden: false).frame(height: 80)
        Page(html: "<title>Nobody sees it</title>", hidden: true).frame(height: 20)
      }
    }
  }
}
