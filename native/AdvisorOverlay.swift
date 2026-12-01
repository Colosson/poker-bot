// Always-on-top status panel for the PPPoker auto mode. Shows the action the
// engine chose, the live table state it read (cards, board, pot, position)
// and the last few hands, without stealing focus.
//
// Protocol: one JSON object per line on stdin, one reply line on stdout.
//   {"op":"show","text":"Subir a 0.36","subtitle":"TT · SB · 203 BB",
//    "body":"board 5s 8h · pot 0.16\nequity 0.30 · odds 0.33\n──────\nTT SB raise 4x\n…"}
//   {"op":"hide"}   {"op":"quit"}

import AppKit
import Foundation

private typealias Reply = [String: Any]

private struct Command: Decodable {
    let op: String
    let text: String?
    let subtitle: String?
    let body: String?
}

@MainActor private final class Panel: NSObject {
    private let panel = NSPanel(
        contentRect: NSRect(x: 0, y: 0, width: 400, height: 96),
        styleMask: [.borderless, .nonactivatingPanel],
        backing: .buffered, defer: false)
    private let title = NSTextField(labelWithString: "")
    private let subtitle = NSTextField(labelWithString: "")
    private let body = NSTextField(labelWithString: "")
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
        subtitle.font = .monospacedDigitSystemFont(ofSize: 13, weight: .semibold)
        subtitle.textColor = .secondaryLabelColor
        subtitle.alignment = .center
        subtitle.maximumNumberOfLines = 1
        body.font = .monospacedSystemFont(ofSize: 11, weight: .regular)
        body.textColor = .labelColor
        body.alignment = .left
        body.maximumNumberOfLines = 14

        let stack = NSStackView(views: [title, subtitle, body])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 4
        stack.translatesAutoresizingMaskIntoConstraints = false
        title.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
        subtitle.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
        body.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
        panel.contentView = NSView()
        panel.contentView?.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: panel.contentView!.leadingAnchor, constant: 14),
            stack.trailingAnchor.constraint(equalTo: panel.contentView!.trailingAnchor, constant: -14),
            stack.topAnchor.constraint(equalTo: panel.contentView!.topAnchor, constant: 12),
            stack.bottomAnchor.constraint(lessThanOrEqualTo: panel.contentView!.bottomAnchor, constant: -12),
        ])
        position()
    }

    func position() {
        let screen = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1200, height: 850)
        let x = screen.minX + (screen.width - panel.frame.width) / 2
        let y = screen.maxY - panel.frame.height - 40
        panel.setFrameOrigin(NSPoint(x: x, y: y))
    }

    func show(text: String?, subtitle: String?, body: String?) {
        title.stringValue = text ?? ""
        self.subtitle.stringValue = subtitle ?? ""
        self.body.stringValue = body ?? ""
        let lines = (body ?? "").split(separator: "\n", omittingEmptySubsequences: false).count
        var height = 78.0 + Double(max(0, lines)) * 14.5
        height = min(430, max(96, height))
        let frame = panel.frame
        panel.setFrame(NSRect(x: frame.minX, y: frame.minY, width: 400, height: height),
                       display: true, animate: false)
        position()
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
                show(text: c.text, subtitle: c.subtitle, body: c.body)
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
        let panel = Panel()
        app.setActivationPolicy(.accessory)
        panel.configure()
        DispatchQueue.global(qos: .userInitiated).async {
            while let line = readLine() {
                let finished = DispatchSemaphore(value: 0)
                DispatchQueue.main.async {
                    _ = panel.handle(line)
                    finished.signal()
                }
                finished.wait()
            }
            DispatchQueue.main.async { app.terminate(nil) }
        }
        app.run()
    }
}
