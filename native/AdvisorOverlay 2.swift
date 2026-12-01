// Always-on-top advisor overlay. Shows the recommended action over PPPoker
// without stealing focus, so the human can see it and click themselves.
//
// Protocol: one JSON object per line on stdin, one reply line on stdout.
//   {"op":"show","text":"Subir a 250","subtitle":"equity 0.61 · pot odds 0.23"}
//   {"op":"hide"}   {"op":"quit"}

import AppKit
import Foundation

private typealias Reply = [String: Any]

private struct Command: Decodable {
    let op: String
    let text: String?
    let subtitle: String?
}

@MainActor private final class Overlay: NSObject {
    private let panel = NSPanel(
        contentRect: NSRect(x: 0, y: 0, width: 380, height: 96),
        styleMask: [.borderless, .nonactivatingPanel],
        backing: .buffered, defer: false)
    private let title = NSTextField(labelWithString: "")
    private let subtitle = NSTextField(labelWithString: "")
    private var shown = false

    func configure() {
        panel.level = .floating
        panel.isOpaque = false
        panel.backgroundColor = NSColor.windowBackgroundColor.withAlphaComponent(0.96)
        panel.hasShadow = true
        panel.isMovableByWindowBackground = true
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        panel.hidesOnDeactivate = false

        title.font = .monospacedSystemFont(ofSize: 24, weight: .semibold)
        title.textColor = .labelColor
        title.alignment = .center
        subtitle.font = .monospacedDigitSystemFont(ofSize: 12, weight: .regular)
        subtitle.textColor = .secondaryLabelColor
        subtitle.alignment = .center
        subtitle.maximumNumberOfLines = 2

        let stack = NSStackView(views: [title, subtitle])
        stack.orientation = .vertical
        stack.alignment = .centerX
        stack.spacing = 6
        stack.translatesAutoresizingMaskIntoConstraints = false
        panel.contentView = NSView()
        panel.contentView?.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: panel.contentView!.leadingAnchor, constant: 12),
            stack.trailingAnchor.constraint(equalTo: panel.contentView!.trailingAnchor, constant: -12),
            stack.centerYAnchor.constraint(equalTo: panel.contentView!.centerYAnchor),
        ])
        position()
    }

    func position() {
        let screen = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1200, height: 850)
        let x = screen.minX + (screen.width - panel.frame.width) / 2
        let y = screen.maxY - panel.frame.height - 40
        panel.setFrameOrigin(NSPoint(x: x, y: y))
    }

    func show(text: String?, subtitle: String?) {
        title.stringValue = text ?? ""
        self.subtitle.stringValue = subtitle ?? ""
        if !shown {
            shown = true
            panel.orderFrontRegardless()
        }
    }

    func hide() {
        shown = false
        panel.orderOut(nil)
    }

    func handle(_ line: String) -> Bool {
        do {
            let c = try JSONDecoder().decode(Command.self, from: Data(line.utf8))
            switch c.op {
            case "show":
                show(text: c.text, subtitle: c.subtitle)
                write(["ok": true, "shown": true])
            case "hide":
                hide()
                write(["ok": true, "shown": false])
            case "quit":
                write(["ok": true])
                return false
            default:
                throw NSError(domain: "AdvisorOverlay", code: 1,
                              userInfo: [NSLocalizedDescriptionKey: "Operación desconocida."])
            }
        } catch {
            write(["ok": false, "error": error.localizedDescription])
        }
        return true
    }

    func write(_ data: Reply) {
        guard var bytes = try? JSONSerialization.data(withJSONObject: data) else { return }
        bytes.append(10)
        FileHandle.standardOutput.write(bytes)
    }
}

@main private struct Main {
    @MainActor static func main() {
        let app = NSApplication.shared
        let overlay = Overlay()
        app.setActivationPolicy(.accessory)
        overlay.configure()
        DispatchQueue.global(qos: .userInitiated).async {
            while let line = readLine() {
                let finished = DispatchSemaphore(value: 0)
                DispatchQueue.main.async {
                    _ = overlay.handle(line)
                    finished.signal()
                }
                finished.wait()
            }
            DispatchQueue.main.async { app.terminate(nil) }
        }
        app.run()
    }
}
