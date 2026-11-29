import AppKit
import CoreGraphics
import Foundation
import ImageIO
import QuartzCore
import ScreenCaptureKit
import UniformTypeIdentifiers

private let boardSize = CGSize(width: 1000, height: 640)
private typealias Reply = [String: Any]

private struct Failure: Error, LocalizedError {
    let message: String
    init(_ message: String) { self.message = message }
    var errorDescription: String? { message }
}

private struct Command: Decodable {
    let op: String
    let png, path: String?
    let hand, seq, x, y: Int?
}

private struct Revision: Equatable {
    let hand, seq: Int
    init(_ command: Command) throws {
        guard let h = command.hand, h > 0, let s = command.seq, s >= 0 else {
            throw Failure("Falta la versión válida de mano y acción.")
        }
        hand = h
        seq = s
    }
}

private struct Click {
    let x, y: Int
    let rev: Revision
    var reply: Reply { ["click": [x, y], "hand": rev.hand, "seq": rev.seq] }
}

private final class BoardWindow: NSWindow {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { true }
}

private final class BoardView: NSView {
    override var isFlipped: Bool { true }
    override var isOpaque: Bool { true }
    override var acceptsFirstResponder: Bool { true }
    var image: NSImage?
    var revision: Revision?
    var onClick: ((Click) -> Void)?
    var onHumanDown: (() -> Void)?
    var injecting = false
    private var down: Click?

    override func draw(_ dirtyRect: NSRect) {
        NSColor.white.setFill()
        bounds.fill()
        NSGraphicsContext.current?.imageInterpolation = .none
        image?.draw(in: bounds, from: .zero, operation: .copy, fraction: 1,
                    respectFlipped: true, hints: [.interpolation: NSImageInterpolation.none.rawValue])
    }

    private func point(_ event: NSEvent) -> Click? {
        let p = convert(event.locationInWindow, from: nil)
        guard bounds.contains(p), let rev = revision else { return nil }
        return Click(x: Int(floor(p.x)), y: Int(floor(p.y)), rev: rev)
    }
    override func mouseDown(with event: NSEvent) {
        down = point(event)
        if !injecting { onHumanDown?() }
    }
    override func mouseUp(with event: NSEvent) {
        defer { down = nil }
        guard let start = down, let end = point(event), start.rev == end.rev,
              abs(start.x - end.x) < 5, abs(start.y - end.y) < 5 else { return }
        onClick?(end)
    }
    override func keyDown(with event: NSEvent) {
        if event.keyCode == 53 {
            window?.close()
        } else {
            super.keyDown(with: event)
        }
    }
}

@MainActor private final class Host: NSObject, NSWindowDelegate, NSApplicationDelegate {
    let canvas = BoardView(frame: CGRect(origin: .zero, size: boardSize))
    let window = BoardWindow(contentRect: CGRect(origin: .zero, size: boardSize),
                             styleMask: [.borderless], backing: .buffered, defer: false)
    var closed = false
    var epoch: UInt = 0
    var captureTime: TimeInterval?
    var human: Click?
    var receipt: Click?
    var shown = false
    let testing = CommandLine.arguments.contains("--test")

    func configure() {
        window.title = "Mesa de práctica"
        window.isReleasedWhenClosed = false
        window.colorSpace = .sRGB
        window.isOpaque = true
        window.hasShadow = false
        window.contentView = canvas
        window.delegate = self
        window.center()
        canvas.onHumanDown = { [weak self] in self?.invalidate() }
        canvas.onClick = { [weak self] point in
            guard let self = self else { return }
            if self.canvas.injecting {
                self.receipt = point
            } else {
                self.human = point
            }
        }
    }

    func invalidate() {
        captureTime = nil
        epoch &+= 1
    }
    func windowDidResignKey(_ notification: Notification) { invalidate(); human = nil }
    func applicationDidResignActive(_ notification: Notification) { invalidate(); human = nil }
    func windowWillClose(_ notification: Notification) { closed = true; invalidate(); human = nil }

    func ensureFront() throws {
        guard !closed, shown, canvas.revision != nil else {
            throw Failure("La ventana de práctica no está abierta.")
        }
        guard NSApp.isActive, window.isKeyWindow, window.isVisible, !window.isMiniaturized,
              window.occlusionState.contains(.visible),
              NSWorkspace.shared.frontmostApplication?.processIdentifier == ProcessInfo.processInfo.processIdentifier
        else { throw Failure("Pausa por foco. Trae Mesa de práctica al frente.") }
        guard NSApp.modalWindow == nil, window.attachedSheet == nil, window.contentView === canvas,
              canvas.bounds.size == boardSize else {
            throw Failure("Pausa: la mesa tiene un diálogo o dimensiones inesperadas.")
        }
    }

    func fileURL(_ path: String?) throws -> URL {
        guard let path = path, (path as NSString).isAbsolutePath else {
            throw Failure("Se necesita la ruta absoluta del PNG.")
        }
        return URL(fileURLWithPath: path)
    }

    func show(_ command: Command) async throws -> Reply {
        let rev = try Revision(command)
        if closed { throw Failure("La ventana se cerró.") }
        if let previous = canvas.revision, rev.hand < previous.hand ||
            (rev.hand == previous.hand && rev.seq < previous.seq) {
            throw Failure("Se descartó una versión anterior de la mesa.")
        }
        let url = try fileURL(command.png)
        guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
              CGImageSourceGetType(source) == UTType.png.identifier as CFString,
              let image = CGImageSourceCreateImageAtIndex(source, 0, nil),
              image.width == Int(boardSize.width), image.height == Int(boardSize.height)
        else { throw Failure("Se requiere un PNG válido de 1000 × 640.") }
        invalidate()
        human = nil
        canvas.revision = rev
        canvas.image = NSImage(cgImage: image, size: boardSize)
        if !shown {
            shown = true
            window.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
            window.makeFirstResponder(canvas)
        }
        canvas.needsDisplay = true
        canvas.displayIfNeeded()
        window.displayIfNeeded()
        CATransaction.flush()
        // WindowServer commits asynchronously across its display boundary.
        try await Task.sleep(nanoseconds: 55_000_000)
        return ["hand": rev.hand, "seq": rev.seq, "window": window.windowNumber]
    }

    func capture(to url: URL) async throws -> Reply {
        invalidate()
        try ensureFront()
        let token = epoch
        let rev = canvas.revision!
        let content: SCShareableContent
        if #available(macOS 14.4, *) {
            // Redacted inventory of this process's own capturable surfaces.
            content = try await SCShareableContent.currentProcess
        } else {
            guard CGPreflightScreenCaptureAccess() || (!testing && CGRequestScreenCaptureAccess()) else {
                throw Failure("macOS requiere habilitar Grabación de pantalla para el proceso que inicia la mesa y volver a abrirlo.")
            }
            content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
        }
        let pid = ProcessInfo.processInfo.processIdentifier
        guard let target = content.windows.first(where: {
            $0.windowID == CGWindowID(window.windowNumber) && $0.owningApplication?.processID == pid
        }) else { throw Failure("ScreenCaptureKit no encontró la ventana propia visible.") }
        let logicalWidth = Int(boardSize.width), logicalHeight = Int(boardSize.height)
        let scale = max(1, Int(window.backingScaleFactor.rounded()))
        let config = SCStreamConfiguration()
        config.width = logicalWidth * scale
        config.height = logicalHeight * scale
        config.showsCursor = false
        config.ignoreShadowsSingleWindow = true
        config.captureResolution = .best
        config.colorSpaceName = CGColorSpace.sRGB
        if #available(macOS 14.2, *) { config.includeChildWindows = false }
        let filter = SCContentFilter(desktopIndependentWindow: target)
        let image = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: config)
        try ensureFront()
        guard epoch == token, canvas.revision == rev,
              image.width == config.width, image.height == config.height else {
            throw Failure("La ventana cambió durante la captura.")
        }
        let data = NSMutableData()
        guard let destination = CGImageDestinationCreateWithData(data, UTType.png.identifier as CFString, 1, nil)
        else { throw Failure("No se pudo codificar la captura de pantalla.") }
        guard let srgb = CGColorSpace(name: CGColorSpace.sRGB),
              let context = CGContext(data: nil, width: logicalWidth, height: logicalHeight,
                bitsPerComponent: 8, bytesPerRow: logicalWidth * 4, space: srgb,
                bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else {
            throw Failure("No se pudo normalizar la captura Retina.")
        }
        context.interpolationQuality = .none
        context.draw(image, in: CGRect(origin: .zero, size: boardSize))
        guard let normalized = context.makeImage() else { throw Failure("Captura incompleta.") }
        CGImageDestinationAddImage(destination, normalized, nil)
        guard CGImageDestinationFinalize(destination) else { throw Failure("Falló la captura PNG.") }
        try (data as Data).write(to: url, options: .atomic)
        captureTime = ProcessInfo.processInfo.systemUptime
        return ["hand": rev.hand, "seq": rev.seq, "width": logicalWidth, "height": logicalHeight]
    }

    func click(_ command: Command) throws -> Reply {
        try ensureFront()
        let rev = try Revision(command)
        guard rev == canvas.revision, let stamp = captureTime,
              ProcessInfo.processInfo.systemUptime - stamp <= 30, human == nil else {
            throw Failure("El clic necesita una captura nueva de esta mano y acción.")
        }
        invalidate()
        guard let x = command.x, let y = command.y, x >= 0, y >= 0,
              x < Int(boardSize.width), y < Int(boardSize.height) else {
            throw Failure("Clic fuera del lienzo.")
        }
        let point = canvas.convert(NSPoint(x: Double(x) + 0.5, y: Double(y) + 0.5), to: nil)
        let screen = window.convertPoint(toScreen: point)
        guard NSWindow.windowNumber(at: screen, belowWindowWithWindowNumber: 0) == window.windowNumber else {
            throw Failure("El destino está cubierto por otra ventana.")
        }
        receipt = nil
        canvas.injecting = true
        defer { canvas.injecting = false }
        for type in [NSEvent.EventType.leftMouseDown, .leftMouseUp] {
            guard let event = NSEvent.mouseEvent(with: type, location: point, modifierFlags: [],
                timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: window.windowNumber,
                context: nil, eventNumber: 0, clickCount: 1, pressure: type == .leftMouseDown ? 1 : 0)
            else { throw Failure("AppKit no pudo generar el evento dirigido.") }
            window.sendEvent(event)
        }
        guard let received = receipt, received.x == x, received.y == y, received.rev == rev
        else { throw Failure("La vista de la mesa no recibió el clic.") }
        return received.reply
    }

    func handle(_ line: String) async -> Bool {
        do {
            let c = try JSONDecoder().decode(Command.self, from: Data(line.utf8))
            var result: Reply
            switch c.op {
            case "show": result = try await show(c)
            case "capture": result = try await capture(to: fileURL(c.path))
            case "click": result = try click(c)
            case "poll":
                if closed { throw Failure("La ventana se cerró.") }
                if let p = human { result = p.reply; human = nil }
                else { result = ["click": NSNull()] }
            case "quit": write(["ok": true]); return false
            default: throw Failure("Operación desconocida.")
            }
            result["ok"] = true
            write(result)
        } catch {
            invalidate()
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
        let host = Host()
        app.setActivationPolicy(.regular)
        app.delegate = host
        host.configure()
        DispatchQueue.global(qos: .userInitiated).async {
            while let line = readLine() {
                let finished = DispatchSemaphore(value: 0)
                DispatchQueue.main.async {
                    Task { @MainActor in
                        let keepRunning = await host.handle(line)
                        finished.signal()
                        if !keepRunning { app.terminate(nil) }
                    }
                }
                finished.wait()
            }
            DispatchQueue.main.async { app.terminate(nil) }
        }
        app.run()
    }
}
