import AppKit

// This test app owns the only window the manual AX probe may inspect.
final class Counter: NSObject {
    @objc func click(_ sender: NSButton) {
        sender.title = "Done"
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.regular)
let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 240, height: 100),
                      styleMask: [.titled, .closable], backing: .buffered, defer: false)
window.title = "Counter"
let target = Counter()
let button = NSButton(title: "Increment", target: target, action: #selector(Counter.click(_:)))
button.frame = NSRect(x: 40, y: 20, width: 160, height: 48)
window.contentView!.addSubview(button)
window.orderBack(nil)
window.makeMain()
DispatchQueue.main.async {
    print("READY")
    fflush(stdout)
}
DispatchQueue.main.asyncAfter(deadline: .now() + 15) { app.terminate(nil) }
app.run()
