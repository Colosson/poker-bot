// Detect, capture and click the local PPPoker macOS client's table windows.
//
// Window *detection* uses CGWindowList (owner names need no special permission).
// Screen *capture* uses ScreenCaptureKit on an external window and requires
// Screen Recording permission. *Click* posts HID mouse events and requires
// Accessibility permission. Both permissions belong to the process that
// launches this helper (usually Terminal or iTerm), not to this binary.
//
// Protocol: one JSON object per line on stdin, one reply line on stdout.
// Failures return `ok: false` with a readable `error`. Coordinates and
// dimensions are logical points/pixels, top-left origin.

import AppKit
import ApplicationServices
import CoreGraphics
import Foundation
import ImageIO
import ScreenCaptureKit
import UniformTypeIdentifiers
import Vision

private typealias Reply = [String: Any]

private struct Failure: Error, LocalizedError {
    let message: String
    init(_ message: String) { self.message = message }
    var errorDescription: String? { message }
}

private struct Command: Decodable {
    let op: String
    let all: Bool?
    let window_id: UInt32?
    let path: String?
    let x: Int?
    let y: Int?
}

private func normalizedName(_ name: String?) -> String {
    guard let name = name else { return "" }
    return name.lowercased().filter { $0.isLetter || $0.isNumber }
}

private func isPPPokerName(_ name: String?) -> Bool {
    ["pppoker", "pppokerhomegames"].contains(normalizedName(name))
}

private func isPPPokerBundle(_ bundle: String?) -> Bool {
    guard let bundle = bundle else { return false }
    return bundle.lowercased().split(separator: ".").contains("pppoker")
}

private func isPPPoker(_ name: String?, _ bundle: String?) -> Bool {
    isPPPokerName(name) || isPPPokerBundle(bundle)
}

private func asInt(_ value: Any?) -> Int? {
    if let v = value as? Int { return v }
    if let v = value as? Int32 { return Int(v) }
    if let v = value as? Int64 { return Int(v) }
    if let v = value as? NSNumber { return v.intValue }
    return nil
}

private func asUInt32(_ value: Any?) -> UInt32? {
    if let v = value as? UInt32 { return v }
    if let v = value as? Int { return UInt32(v) }
    if let v = value as? NSNumber { return v.uint32Value }
    return nil
}

private func writePNG(_ image: CGImage, to url: URL) throws {
    let data = NSMutableData()
    guard let dest = CGImageDestinationCreateWithData(data, UTType.png.identifier as CFString, 1, nil) else {
        throw Failure("No se pudo codificar la captura PNG.")
    }
    CGImageDestinationAddImage(dest, image, nil)
    guard CGImageDestinationFinalize(dest) else { throw Failure("Falló la captura PNG.") }
    try (data as Data).write(to: url, options: .atomic)
}

private func normalize(_ image: CGImage, width: Int, height: Int) throws -> CGImage {
    guard let srgb = CGColorSpace(name: CGColorSpace.sRGB),
          let context = CGContext(data: nil, width: width, height: height,
            bitsPerComponent: 8, bytesPerRow: width * 4, space: srgb,
            bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else {
        throw Failure("No se pudo normalizar la captura Retina.")
    }
    context.interpolationQuality = .none
    context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
    guard let out = context.makeImage() else { throw Failure("Captura incompleta.") }
    return out
}

@MainActor private final class Scout: NSObject {
    func pppokerApps(_ all: Bool) -> [[String: Any]] {
        NSWorkspace.shared.runningApplications
            .filter { all || isPPPoker($0.localizedName, $0.bundleIdentifier) }
            .map {
                ["name": $0.localizedName ?? "",
                 "bundle_id": $0.bundleIdentifier ?? "",
                 "pid": $0.processIdentifier]
            }
    }

    func rawWindowList() -> [[String: Any]] {
        guard let raw = CGWindowListCopyWindowInfo(
            [.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]]
        else { return [] }
        return raw
    }

    func windowRecords(_ all: Bool) -> [[String: Any]] {
        let pids = Set(pppokerApps(false).compactMap { $0["pid"] as? pid_t })
        var records: [[String: Any]] = []
        for info in rawWindowList() {
            let owner = info[kCGWindowOwnerName as String] as? String ?? ""
            let pid = asInt(info[kCGWindowOwnerPID as String]) ?? 0
            let matched = isPPPokerName(owner) || pids.contains(pid_t(pid))
            if !all && !matched { continue }
            let bounds = info[kCGWindowBounds as String] as? NSDictionary
            records.append([
                "window_id": asUInt32(info[kCGWindowNumber as String]) ?? 0,
                "owner": owner,
                "pid": pid,
                "title": info[kCGWindowName as String] as? String ?? "",
                "x": asInt(bounds?["X"]) ?? 0,
                "y": asInt(bounds?["Y"]) ?? 0,
                "width": asInt(bounds?["Width"]) ?? 0,
                "height": asInt(bounds?["Height"]) ?? 0,
                "layer": asInt(info[kCGWindowLayer as String]) ?? 0,
            ])
        }
        return records
    }

    func windowFrame(_ id: UInt32) -> CGRect? {
        for info in rawWindowList() where asUInt32(info[kCGWindowNumber as String]) == id {
            if let bounds = info[kCGWindowBounds as String] as? NSDictionary {
                return CGRect(x: CGFloat(asInt(bounds["X"]) ?? 0),
                              y: CGFloat(asInt(bounds["Y"]) ?? 0),
                              width: CGFloat(asInt(bounds["Width"]) ?? 0),
                              height: CGFloat(asInt(bounds["Height"]) ?? 0))
            }
        }
        return nil
    }

    func frontmost() -> Reply {
        guard let app = NSWorkspace.shared.frontmostApplication else {
            return ["frontmost": false]
        }
        let matched = isPPPoker(app.localizedName, app.bundleIdentifier)
        let windows = windowRecords(false)
        let chosen = windows.max {
            ($0["width"] as? Int ?? 0) * ($0["height"] as? Int ?? 0)
                < ($1["width"] as? Int ?? 0) * ($1["height"] as? Int ?? 0)
        }
        return ["frontmost": matched,
                "owner": app.localizedName ?? "",
                "bundle_id": app.bundleIdentifier ?? "",
                "pid": app.processIdentifier,
                "window_id": chosen?["window_id"] ?? 0,
                "width": chosen?["width"] ?? 0,
                "height": chosen?["height"] ?? 0]
    }

    func capture(windowID: UInt32?, to url: URL) async throws -> Reply {
        if !CGPreflightScreenCaptureAccess() {
            CGRequestScreenCaptureAccess()
            throw Failure("Concede Grabación de pantalla a la terminal que ejecuta el detector "
                          + "(Ajustes del Sistema → Privacidad y seguridad → Grabación de pantalla) "
                          + "y vuelve a intentarlo.")
        }
        let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
        let pppokerWindows = content.windows.filter {
            let app = $0.owningApplication
            return isPPPoker(app?.applicationName, app?.bundleIdentifier)
        }
        let target: SCWindow
        if let id = windowID, let found = content.windows.first(where: { $0.windowID == id }) {
            target = found
        } else if let found = pppokerWindows.max(by: {
            $0.frame.width * $0.frame.height < $1.frame.width * $1.frame.height
        }) {
            target = found
        } else {
            throw Failure("No se encontró una ventana de PPPoker visible y en pantalla.")
        }
        let width = Int(target.frame.width.rounded())
        let height = Int(target.frame.height.rounded())
        guard width > 0, height > 0 else {
            throw Failure("La ventana de PPPoker no tiene dimensiones válidas.")
        }
        let config = SCStreamConfiguration()
        config.width = width
        config.height = height
        config.showsCursor = false
        config.ignoreShadowsSingleWindow = true
        config.captureResolution = .best
        config.colorSpaceName = CGColorSpace.sRGB
        if #available(macOS 14.2, *) { config.includeChildWindows = false }
        let filter = SCContentFilter(desktopIndependentWindow: target)
        let image = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: config)
        // Normalize Retina captures to logical pixels, matching the local reader.
        let normalized = try normalize(image, width: width, height: height)
        try writePNG(normalized, to: url)
        return ["window_id": target.windowID,
                "owner": target.owningApplication?.applicationName ?? "",
                "title": target.title ?? "",
                "width": image.width,
                "height": image.height]
    }

    func click(windowID: UInt32, x: Int, y: Int) throws -> Reply {
        guard AXIsProcessTrusted() else {
            throw Failure("macOS requiere habilitar Accesibilidad para la terminal que ejecuta el controlador "
                          + "(Ajustes del Sistema → Privacidad y seguridad → Accesibilidad) y volver a intentarlo.")
        }
        guard let frame = windowFrame(windowID) else {
            throw Failure("La ventana de PPPoker no está visible en pantalla.")
        }
        guard x >= 0, y >= 0, x < Int(frame.width), y < Int(frame.height) else {
            throw Failure("Clic fuera de los límites de la ventana.")
        }
        // CGWindowList bounds and CGEvent mouse positions share the top-left origin.
        let point = CGPoint(x: frame.minX + CGFloat(x) + 0.5, y: frame.minY + CGFloat(y) + 0.5)
        let source = CGEventSource(stateID: .hidSystemState)
        for type in [CGEventType.leftMouseDown, .leftMouseUp] {
            guard let event = CGEvent(mouseEventSource: source, mouseType: type,
                                      mouseCursorPosition: point, mouseButton: .left) else {
                throw Failure("No se pudo generar el evento de ratón.")
            }
            event.post(tap: .cghidEventTap)
        }
        return ["click": [x, y], "window_id": windowID,
                "screen": [Int(point.x.rounded()), Int(point.y.rounded())]]
    }

    func ocr(_ path: String) throws -> Reply {
        let url = URL(fileURLWithPath: path)
        guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
              let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
            throw Failure("No se pudo leer la captura para OCR.")
        }
        let request = VNRecognizeTextRequest()
        request.recognitionLevel = .accurate
        request.usesLanguageCorrection = false
        request.recognitionLanguages = ["en-US"]
        let handler = VNImageRequestHandler(cgImage: image, options: [:])
        try handler.perform([request])
        let w = image.width, h = image.height
        var items: [[String: Any]] = []
        for obs in request.results ?? [] {
            guard let candidate = obs.topCandidates(1).first else { continue }
            let box = obs.boundingBox
            let px = Int((box.origin.x * CGFloat(w)).rounded())
            let py = Int(((1 - box.origin.y - box.size.height) * CGFloat(h)).rounded())
            let pw = Int((box.size.width * CGFloat(w)).rounded())
            let ph = Int((box.size.height * CGFloat(h)).rounded())
            items.append(["text": candidate.string, "x": px, "y": py,
                          "w": pw, "h": ph,
                          "conf": (Double(candidate.confidence) * 1000).rounded() / 1000])
        }
        return ["width": w, "height": h, "items": items]
    }

    func handle(_ line: String) async -> Bool {
        do {
            let c = try JSONDecoder().decode(Command.self, from: Data(line.utf8))
            var result: Reply
            switch c.op {
            case "apps":
                result = ["apps": pppokerApps(c.all ?? false)]
            case "list":
                result = ["windows": windowRecords(c.all ?? false)]
            case "frontmost":
                result = frontmost()
            case "permissions":
                result = ["screen_recording": CGPreflightScreenCaptureAccess(),
                          "accessibility": AXIsProcessTrusted()]
            case "ocr":
                guard let path = c.path, (path as NSString).isAbsolutePath else {
                    throw Failure("Se necesita la ruta absoluta de la captura para OCR.")
                }
                result = try ocr(path)
            case "capture":
                guard let path = c.path, (path as NSString).isAbsolutePath else {
                    throw Failure("Se necesita la ruta absoluta de salida del PNG.")
                }
                result = try await capture(windowID: c.window_id, to: URL(fileURLWithPath: path))
            case "click":
                guard let id = c.window_id, let x = c.x, let y = c.y else {
                    throw Failure("El clic necesita window_id, x e y.")
                }
                result = try click(windowID: id, x: x, y: y)
            case "quit":
                write(["ok": true])
                return false
            default:
                throw Failure("Operación desconocida.")
            }
            result["ok"] = true
            write(result)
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
        let scout = Scout()
        app.setActivationPolicy(.accessory)
        DispatchQueue.global(qos: .userInitiated).async {
            while let line = readLine() {
                let finished = DispatchSemaphore(value: 0)
                DispatchQueue.main.async {
                    Task { @MainActor in
                        let keepRunning = await scout.handle(line)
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
