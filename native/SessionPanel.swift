import AppKit
import Foundation

private typealias Payload = [String: Any]

private enum SessionMode: String {
    case practice, manual

    var title: String {
        self == .practice ? "Mesa de práctica" : "PPPoker · registro manual"
    }
}

private func option(_ name: String) -> String? {
    let args = CommandLine.arguments
    guard let index = args.firstIndex(of: name), index + 1 < args.count else { return nil }
    return args[index + 1]
}

private func chipAmount(_ raw: String) -> Int? {
    let clean = raw.trimmingCharacters(in: .whitespacesAndNewlines)
    guard clean.range(of: "^(?:[0-9]+|[0-9]{1,3}(?:[.][0-9]{3})+)$", options: .regularExpression) != nil else { return nil }
    return Int(clean.replacingOccurrences(of: ".", with: ""))
}

private func isPPPoker(_ app: NSRunningApplication?) -> Bool {
    guard let app = app else { return false }
    let name = (app.localizedName ?? "").lowercased().filter { $0.isLetter || $0.isNumber }
    let bundle = (app.bundleIdentifier ?? "").lowercased().split(separator: ".")
    return ["pppoker", "pppokerhomegames"].contains(name) || bundle.contains("pppoker")
}

@MainActor private final class SessionPanel: NSObject, NSApplicationDelegate, NSWindowDelegate {
    private let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 425, height: 460),
        styleMask: [.titled, .closable, .miniaturizable], backing: .buffered, defer: false)
    private let root = NSStackView()
    private let modes = NSPopUpButton()
    private let stateLabel = NSTextField(labelWithString: "Conectando…")
    private let message = NSTextField(wrappingLabelWithString: "")
    private let footnote = NSTextField(wrappingLabelWithString: "")
    private let manualSection = NSStackView()
    private var values: [String: NSTextField] = [:]
    private var start = NSButton()
    private var stop = NSButton()
    private var report = NSButton()
    private var handButtons: [NSButton] = []
    private var fundingButtons: [NSButton] = []
    private var latest: Payload = [:]
    private var pendingReplies: [String] = []
    private var keepSelection = false
    private var receiving = false, commandPending = false, connected = false, closing = false
    private var timer: Timer?
    private var python: Process?
    private var input: FileHandle?
    private var selected: SessionMode { modes.indexOfSelectedItem == 1 ? .manual : .practice }
    private var status: String { latest["status"] as? String ?? "idle" }
    private var active: Bool { ["running", "starting", "stopping"].contains(status) }
    private let number = NumberFormatter()

    func applicationDidFinishLaunching(_ notification: Notification) {
        number.locale = Locale(identifier: "es_CO")
        number.numberStyle = .decimal
        number.usesGroupingSeparator = true
        makeWindow()
        if NSWorkspace.shared.runningApplications.contains(where: { isPPPoker($0) }) {
            modes.selectItem(at: 1)
            keepSelection = true
        }
        NSWorkspace.shared.notificationCenter.addObserver(self, selector: #selector(appLaunched(_:)),
            name: NSWorkspace.didLaunchApplicationNotification, object: nil)
        update()
        positionWindow()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        launchBackend()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        timer?.invalidate()
        guard let process = python, process.isRunning else { return .terminateNow }
        if !closing {
            closing = true
            write(["cmd":"shutdown"])
            try? input?.close()
            input = nil
        }
        // The controller handles worker shutdown on this message or on stdin EOF.
        // AppKit's modal termination loop can block callbacks on the main queue.
        return .terminateNow
    }

    @objc private func appLaunched(_ note: Notification) {
        guard !active, !commandPending, !closing,
              isPPPoker(note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication) else { return }
        modes.selectItem(at: 1)
        keepSelection = true
        update()
    }

    private func button(_ title: String, _ action: Selector, symbol: String? = nil) -> NSButton {
        let button = NSButton(title: title, target: self, action: action)
        button.bezelStyle = .rounded
        if let symbol = symbol {
            button.image = NSImage(systemSymbolName: symbol, accessibilityDescription: nil)
            button.imagePosition = .imageLeading
        }
        return button
    }

    private func stack(_ views: [NSView], vertical: Bool = false, spacing: CGFloat = 8) -> NSStackView {
        let view = NSStackView(views: views)
        view.orientation = vertical ? .vertical : .horizontal
        view.alignment = vertical ? .leading : .centerY
        view.spacing = spacing
        return view
    }

    private func fullWidth(_ child: NSView, in parent: NSStackView) {
        parent.addArrangedSubview(child)
        child.widthAnchor.constraint(equalTo: parent.widthAnchor).isActive = true
    }

    private func caption(_ label: NSTextField, size: CGFloat = 12) {
        label.font = .systemFont(ofSize: size)
        label.textColor = .secondaryLabelColor
        label.maximumNumberOfLines = 2
        label.lineBreakMode = .byWordWrapping
    }

    private func card(_ title: String, key: String) -> NSBox {
        let box = NSBox()
        box.boxType = .custom
        box.titlePosition = .noTitle
        box.borderWidth = 1
        box.borderColor = .separatorColor
        box.cornerRadius = 9
        box.fillColor = .controlBackgroundColor
        box.contentViewMargins = .zero
        let name = NSTextField(labelWithString: title)
        caption(name, size: 11)
        let value = NSTextField(labelWithString: "—")
        value.font = .monospacedDigitSystemFont(ofSize: 17, weight: .semibold)
        value.setAccessibilityLabel(title)
        value.lineBreakMode = .byTruncatingTail
        let column = stack([name, value], vertical: true, spacing: 3)
        let content = NSView()
        box.contentView = content
        content.addSubview(column)
        column.translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([
            column.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 9),
            column.trailingAnchor.constraint(lessThanOrEqualTo: content.trailingAnchor, constant: -4),
            column.centerYAnchor.constraint(equalTo: content.centerYAnchor),
            box.heightAnchor.constraint(equalToConstant: 59)
        ])
        values[key] = value
        return box
    }

    private func makeWindow() {
        window.title = "Panel de póker"
        window.delegate = self
        let base = NSView()
        window.contentView = base
        root.orientation = .vertical
        root.alignment = .leading
        root.spacing = 12
        root.translatesAutoresizingMaskIntoConstraints = false
        base.addSubview(root)
        NSLayoutConstraint.activate([
            root.leadingAnchor.constraint(equalTo: base.leadingAnchor, constant: 18),
            root.trailingAnchor.constraint(equalTo: base.trailingAnchor, constant: -18),
            root.topAnchor.constraint(equalTo: base.topAnchor, constant: 17)
        ])

        modes.addItems(withTitles: [SessionMode.practice.title, SessionMode.manual.title])
        modes.target = self
        modes.action = #selector(modeChanged)
        modes.setAccessibilityLabel("Modo de sesión")
        stateLabel.font = .monospacedDigitSystemFont(ofSize: 12, weight: .medium)
        stateLabel.textColor = .secondaryLabelColor
        let spacer = NSView()
        spacer.setContentHuggingPriority(.defaultLow, for: .horizontal)
        fullWidth(stack([modes, spacer, stateLabel]), in: root)
        start = button("Start", #selector(begin), symbol: "play.fill")
        stop = button("Stop", #selector(endSession), symbol: "stop.fill")
        start.controlSize = .large
        stop.controlSize = .large
        start.bezelColor = .systemGreen
        start.setAccessibilityLabel("Start · iniciar sesión")
        stop.setAccessibilityLabel("Stop · detener sesión")
        let controls = stack([start, stop])
        controls.distribution = .fillEqually
        fullWidth(controls, in: root)
        caption(message)
        message.heightAnchor.constraint(equalToConstant: 32).isActive = true
        fullWidth(message, in: root)

        for line in [[("Manos", "hands"), ("Stack · fichas", "stack"), ("Neto · fichas", "net")],
                     [("BB/100", "bb100"), ("VPIP", "vpip_pct"), ("PFR", "pfr_pct")]] {
            let row = stack(line.map { card($0.0, key: $0.1) }, spacing: 6)
            row.distribution = .fillEqually
            fullWidth(row, in: root)
        }
        caption(footnote, size: 11)
        footnote.heightAnchor.constraint(equalToConstant: 32).isActive = true
        fullWidth(footnote, in: root)

        manualSection.orientation = .vertical
        manualSection.alignment = .leading
        manualSection.spacing = 6
        let manualTitle = NSTextField(labelWithString: "Registrar una mano terminada")
        manualTitle.font = .systemFont(ofSize: 13, weight: .semibold)
        manualSection.addArrangedSubview(manualTitle)
        let hands = [("Sin entrada voluntaria", "folded"), ("Pagó sin subir", "vpip"),
                     ("Subió preflop", "pfr"), ("Sin clasificar", "unknown")]
        for (title, kind) in hands {
            let control = button(title, #selector(recordHand(_:)))
            control.identifier = NSUserInterfaceItemIdentifier(kind)
            handButtons.append(control)
        }
        for pair in [Array(handButtons.prefix(2)), Array(handButtons.suffix(2))] {
            let row = stack(pair)
            row.distribution = .fillEqually
            fullWidth(row, in: manualSection)
        }
        fundingButtons = [button("Actualizar stack…", #selector(updateStack)),
                          button("Añadir recompra…", #selector(addRebuy))]
        let funding = stack(fundingButtons)
        funding.distribution = .fillEqually
        fullWidth(funding, in: manualSection)
        fullWidth(manualSection, in: root)
        report = button("Abrir informe", #selector(openReport), symbol: "doc.text")
        root.addArrangedSubview(report)
    }

    private func positionWindow() {
        let screen = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1200, height: 850)
        window.setFrameTopLeftPoint(NSPoint(x: screen.maxX - window.frame.width - 16, y: screen.maxY - 20))
    }

    private func launchBackend() {
        let project = Bundle.main.bundleURL.deletingLastPathComponent()
        let script = option("--backend").map { URL(fileURLWithPath: $0) } ?? project.appendingPathComponent("panel.py")
        let directory = script.deletingLastPathComponent()
        let venv = directory.appendingPathComponent(".venv/bin/python").path
        let path = option("--python") ?? (FileManager.default.isExecutableFile(atPath: venv) ? venv : "/usr/bin/python3")
        let process = Process(), to = Pipe(), from = Pipe()
        process.executableURL = URL(fileURLWithPath: path)
        process.arguments = ["-u", script.path]
        process.currentDirectoryURL = directory
        process.standardInput = to
        process.standardOutput = from
        process.standardError = FileHandle.standardError
        process.terminationHandler = { [weak self] _ in
            DispatchQueue.main.async { self?.backendEnded() }
        }
        do {
            try process.run()
        } catch {
            showError(error.localizedDescription)
            return
        }
        python = process
        input = to.fileHandleForWriting
        let reader = from.fileHandleForReading
        DispatchQueue.global(qos: .userInitiated).async {
            var buffer = Data()
            while true {
                let chunk = reader.availableData
                guard !chunk.isEmpty else { break }
                buffer.append(chunk)
                while let newline = buffer.firstIndex(of: 10) {
                    let line = Data(buffer[..<newline])
                    buffer.removeSubrange(...newline)
                    DispatchQueue.main.async { self.receive(line) }
                }
            }
        }
        timer = Timer.scheduledTimer(withTimeInterval: 0.85, repeats: true) { [weak self] _ in
            Task { @MainActor in self?.refresh() }
        }
    }

    private func receive(_ data: Data) {
        guard !closing else { return }
        guard let payload = try? JSONSerialization.jsonObject(with: data) as? Payload,
              let _ = payload["status"] as? String else {
            connected = false
            showError("El controlador devolvió una respuesta ilegible.")
            return
        }
        connected = true
        if !pendingReplies.isEmpty {
            if pendingReplies.removeFirst() == "refresh" { receiving = false } else { commandPending = false }
        }
        let restore = latest.isEmpty && !keepSelection && payload["session_id"] is String
        latest = payload
        if active || restore, let mode = payload["mode"] as? String {
            modes.selectItem(at: mode == "manual" ? 1 : 0)
        }
        update()
    }

    private func backendEnded() {
        timer?.invalidate()
        connected = false
        if closing { return }
        if status != "error" || (latest["message"] as? String ?? "").isEmpty {
            showError("El controlador se cerró. Vuelve a abrir el panel para recuperar la sesión.")
        } else { update() }
    }

    private func showError(_ text: String) {
        latest["status"] = "error"
        latest["message"] = text
        commandPending = false
        update()
    }

    private func write(_ payload: Payload) {
        guard let input = input, var data = try? JSONSerialization.data(withJSONObject: payload) else { return }
        data.append(10)
        do {
            try input.write(contentsOf: data)
            if let name = payload["cmd"] as? String { pendingReplies.append(name) }
        }
        catch {
            connected = false
            if !closing { showError("Se interrumpió la conexión con el controlador.") }
        }
    }

    private func command(_ data: Payload) {
        guard connected, !closing, !commandPending else { return }
        commandPending = true
        update()
        write(data)
    }

    private func refresh() {
        guard !closing, connected, !receiving, !commandPending else { return }
        receiving = true
        write(["cmd":"refresh"])
    }

    private func formatted(_ value: NSNumber?, decimals: Int = 0) -> String {
        guard let value = value else { return "—" }
        number.maximumFractionDigits = decimals
        number.minimumFractionDigits = 0
        return number.string(from: value) ?? "—"
    }

    private func update() {
        let states = ["idle":"Listo", "starting":"Iniciando", "running":"En curso",
                      "stopping":"Deteniendo", "stopped":"Detenida", "completed":"Finalizada", "error":"Error"]
        let modelMode = latest["mode"] as? String
        let current = modelMode == selected.rawValue
        let metrics = current ? (latest["metrics"] as? Payload ?? [:]) : [:]
        stateLabel.stringValue = connected || status == "error" ? (current || active ? states[status] ?? "Listo" : "Listo") : "Conectando…"
        if active, let duration = metrics["duration_s"] as? NSNumber {
            let t = max(0, duration.intValue)
            stateLabel.stringValue += String(format: " · %02d:%02d", t / 60, t % 60)
        }
        modes.isEnabled = !active && !commandPending
        start.isEnabled = connected && !active && !commandPending
        stop.isEnabled = connected && (status == "running" || status == "starting") && !commandPending
        manualSection.isHidden = selected != .manual
        let editing = connected && current && selected == .manual && status == "running" && !commandPending
        for b in handButtons + fundingButtons { b.isEnabled = editing }
        let defaultMessage = selected == .practice
            ? "Mesa propia de seis jugadores. Ciegas 5.000 / 10.000 y entrada de 100.000 fichas."
            : "Anota cada mano al terminarla y actualiza tu stack. La sesión se registra en este Mac."
        let detail = (latest["message"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        message.stringValue = (!detail.isEmpty && (status == "error" || (current && status != "idle"))) ? detail : defaultMessage
        message.toolTip = message.stringValue
        for (key, cell) in values {
            let value = metrics[key] as? NSNumber
            let percentage = ["vpip_pct","pfr_pct"].contains(key)
            cell.stringValue = formatted(value, decimals: percentage || key == "bb100" ? 1 : 0)
            if percentage && value != nil { cell.stringValue += " %" }
            if (key == "net" || key == "bb100"), let value = value, value.doubleValue != 0 {
                cell.textColor = value.doubleValue > 0 ? .systemGreen : .systemRed
            } else { cell.textColor = .labelColor }
            cell.toolTip = cell.stringValue
        }
        values["vpip_pct"]?.toolTip = "Porcentaje de manos clasificadas con aporte voluntario preflop."
        values["pfr_pct"]?.toolTip = "Porcentaje de manos clasificadas con alguna subida preflop."
        var notes: [String] = []
        if let paid = metrics["invested"] as? NSNumber { notes.append("Aportado " + formatted(paid)) }
        if let count = metrics["classified_hands"] as? NSNumber { notes.append("Clasificadas " + formatted(count)) }
        if let partial = metrics["partial_hand"] as? NSNumber, partial.boolValue { notes.append("Mano en curso excluida") }
        if let stale = metrics["stale_balance"] as? NSNumber, stale.boolValue { notes.append("Stack pendiente de actualización") }
        footnote.stringValue = notes.isEmpty ? "VPIP y PFR se calculan sobre las manos clasificadas." : notes.joined(separator: "  ·  ")
        footnote.toolTip = footnote.stringValue
        let path = latest["report_path"] as? String ?? ""
        report.isHidden = !current || path.isEmpty
        root.layoutSubtreeIfNeeded()
        let newHeight = ceil(root.fittingSize.height) + 34
        if abs((window.contentView?.frame.height ?? 0) - newHeight) > 1 {
            let old = window.frame
            let frame = window.frameRect(forContentRect: NSRect(x: 0, y: 0, width: 425, height: newHeight))
            window.setFrame(NSRect(x: old.minX, y: old.maxY - frame.height, width: frame.width, height: frame.height), display: true)
        }
    }

    @objc private func modeChanged() { keepSelection = true; update() }
    @objc private func begin() {
        if selected == .practice { command(["cmd":"start","mode":"practice"]); return }
        manualStartDialog(entryText: "100.000", blindText: "10.000")
    }

    private func manualStartDialog(entryText: String, blindText: String, retry: Bool = false) {
        let alert = NSAlert()
        alert.messageText = "Iniciar registro manual"
        alert.informativeText = retry ? "Usa enteros positivos para la entrada y la ciega grande." :
            "Introduce los valores de la mesa en fichas."
        let entry = NSTextField(string: entryText), blind = NSTextField(string: blindText)
        entry.setAccessibilityLabel("Entrada inicial")
        blind.setAccessibilityLabel("Ciega grande")
        entry.nextKeyView = blind
        let grid = NSGridView(views: [[NSTextField(labelWithString: "Entrada inicial"), entry],
                                      [NSTextField(labelWithString: "Ciega grande"), blind]])
        grid.column(at: 1).width = 133
        grid.rowSpacing = 8
        grid.frame = NSRect(x: 0, y: 0, width: 247, height: 52)
        alert.accessoryView = grid
        alert.addButton(withTitle: "Start")
        alert.addButton(withTitle: "Cancelar")
        alert.window.initialFirstResponder = entry
        alert.beginSheetModal(for: window) { [weak self] response in
            guard response == .alertFirstButtonReturn, let self = self else { return }
            guard let amount = chipAmount(entry.stringValue), amount > 0,
                  let bigBlind = chipAmount(blind.stringValue), bigBlind > 0 else {
                self.manualStartDialog(entryText: entry.stringValue, blindText: blind.stringValue, retry: true)
                return
            }
            self.command(["cmd":"start","mode":"manual","entry":amount,"big_blind":bigBlind])
        }
    }
    @objc private func recordHand(_ sender: NSButton) {
        guard let kind = sender.identifier?.rawValue else { return }
        command(["cmd":"hand","kind":kind])
    }
    @objc private func updateStack() { amountDialog("Actualizar stack", cmd:"stack") }
    @objc private func addRebuy() { amountDialog("Añadir recompra", cmd:"rebuy") }

    @objc private func endSession() {
        if selected == .manual {
            amountDialog("Finalizar la sesión", cmd:"stop")
        } else { command(["cmd":"stop"]) }
    }

    private func amountDialog(_ title: String, cmd: String) {
        let alert = NSAlert()
        alert.messageText = title
        alert.informativeText = cmd == "stop" ? "Puedes anotar tu stack final en fichas." :
            (cmd == "stack" ? "Introduce el stack actual que muestra tu mesa." : "Introduce las fichas que añadiste.")
        let text = NSTextField(string: "")
        text.frame = NSRect(x: 0, y: 0, width: 250, height: 24)
        text.placeholderString = cmd == "stop" ? "Stack final (opcional)" : "Fichas, p. ej. 100.000"
        text.setAccessibilityLabel("Cantidad de fichas")
        alert.accessoryView = text
        alert.addButton(withTitle: cmd == "stop" ? "Finalizar" : "Guardar")
        alert.addButton(withTitle: "Cancelar")
        alert.window.initialFirstResponder = text
        alert.beginSheetModal(for: window) { [weak self] response in
            guard response == .alertFirstButtonReturn, let self = self else { return }
            let raw = text.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
            if cmd == "stop", raw.isEmpty { self.command(["cmd":"stop"]); return }
            guard let amount = chipAmount(raw), cmd != "rebuy" || amount > 0 else {
                let feedback = NSAlert()
                feedback.messageText = "Comprueba el importe"
                feedback.informativeText = cmd == "rebuy" ? "La recompra debe ser un entero positivo." : "Escribe un número entero de fichas, incluido cero."
                feedback.beginSheetModal(for: self.window) { _ in self.amountDialog(title, cmd:cmd) }
                return
            }
            self.command(["cmd": cmd, cmd == "stop" ? "stack" : "amount": amount])
        }
    }

    @objc private func openReport() {
        if let path = latest["report_path"] as? String, FileManager.default.fileExists(atPath: path) {
            NSWorkspace.shared.open(URL(fileURLWithPath: path))
        }
    }
}

@main private struct Main {
    @MainActor static func main() {
        signal(SIGPIPE, SIG_IGN)
        let app = NSApplication.shared
        let panel = SessionPanel()
        app.setActivationPolicy(.regular)
        app.delegate = panel
        let menu = NSMenu(), item = NSMenuItem(), actions = NSMenu()
        actions.addItem(withTitle: "Salir del panel", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        item.submenu = actions
        menu.addItem(item)
        let edit = NSMenuItem(), editMenu = NSMenu(title: "Edición")
        editMenu.addItem(withTitle: "Cortar", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "Copiar", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "Pegar", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "Seleccionar todo", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        edit.submenu = editMenu
        menu.addItem(edit)
        app.mainMenu = menu
        withExtendedLifetime(panel) { app.run() }
    }
}
