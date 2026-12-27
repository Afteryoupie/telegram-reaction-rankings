import Cocoa
import WebKit

final class RankingsApp: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate {
    private var window: NSWindow!
    private var webView: WKWebView!
    private var backend: Process?
    private var outputPipe: Pipe?
    private var baseURL: URL?
    private var shuttingDown = false
    private var output = ""

    func applicationDidFinishLaunching(_ notification: Notification) {
        setupMenu()
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        webView = WKWebView(frame: .zero, configuration: config)
        webView.navigationDelegate = self
        webView.uiDelegate = self
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1100, height: 800), styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        window.title = "Telegram 訊息排行榜"
        window.minSize = NSSize(width: 520, height: 480)
        window.contentView = webView
        window.center()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        showStatus("正在啟動 Telegram 訊息排行榜…")
        startBackend()
    }

    private func setupMenu() {
        let bar = NSMenu()
        let appItem = NSMenuItem(); bar.addItem(appItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "關於 Telegram 訊息排行榜", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "隱藏", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "結束 Telegram 訊息排行榜", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu
        let pageItem = NSMenuItem(title: "頁面", action: nil, keyEquivalent: ""); bar.addItem(pageItem)
        let pageMenu = NSMenu(title: "頁面")
        let reload = NSMenuItem(title: "重新載入", action: #selector(reloadPage), keyEquivalent: "r")
        reload.target = self; pageMenu.addItem(reload)
        pageMenu.addItem(withTitle: "關閉視窗", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        pageItem.submenu = pageMenu
        let editItem = NSMenuItem(title: "編輯", action: nil, keyEquivalent: ""); bar.addItem(editItem)
        let editMenu = NSMenu(title: "編輯")
        editMenu.addItem(withTitle: "複製", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "貼上", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "全選", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = editMenu
        NSApp.mainMenu = bar
    }

    private func showStatus(_ text: String) {
        webView.loadHTMLString("""
        <!doctype html><html lang="zh-Hant"><meta charset="utf-8"><style>body{background:#10151c;color:#eef5fb;display:grid;place-items:center;min-height:95vh;margin:0;font:16px -apple-system,system-ui;text-align:center}p{padding:24px}</style><p>\(text)</p></html>
        """, baseURL: nil)
    }

    private func startBackend() {
        guard backend == nil else { return }
        guard let resources = Bundle.main.resourceURL else { showStatus("無法找到應用程式資源。"); return }
        do {
            let dataDir = try FileManager.default.url(for: .applicationSupportDirectory, in: .userDomainMask, appropriateFor: nil, create: true).appendingPathComponent("Telegram Reaction Rankings", isDirectory: true)
            try FileManager.default.createDirectory(at: dataDir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
            let executable = resources.appendingPathComponent("backend/TelegramRankingsBackend")
            let process = Process()
            process.executableURL = executable
            process.currentDirectoryURL = dataDir
            process.arguments = ["--port", "0", "--data-dir", dataDir.path, "--parent-pid", String(ProcessInfo.processInfo.processIdentifier)]
            let pipe = Pipe()
            process.standardOutput = pipe
            process.standardError = pipe
            outputPipe = pipe
            output = ""
            baseURL = nil
            pipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
                let bytes = handle.availableData
                if bytes.isEmpty { handle.readabilityHandler = nil; return }
                let chunk = String(decoding: bytes, as: UTF8.self)
                DispatchQueue.main.async { self?.consume(chunk) }
            }
            process.terminationHandler = { [weak self] finished in
                DispatchQueue.main.async {
                    guard let self = self, self.backend === finished else { return }
                    self.backend = nil
                    self.baseURL = nil
                    self.outputPipe?.fileHandleForReading.readabilityHandler = nil
                    self.outputPipe = nil
                    if !self.shuttingDown { self.showStatus("本機服務已停止。請按 ⌘R 重新啟動。") }
                }
            }
            backend = process
            try process.run()
            DispatchQueue.main.asyncAfter(deadline: .now() + 25) { [weak self, weak process] in
                guard let self = self, self.backend === process, self.baseURL == nil, !self.shuttingDown else { return }
                self.showStatus("本機服務啟動時間較長。請稍候，或按 ⌘R 重試。")
            }
        } catch {
            backend = nil
            outputPipe?.fileHandleForReading.readabilityHandler = nil
            outputPipe = nil
            showStatus("無法啟動本機服務。請確認應用程式已完整安裝後按 ⌘R 重試。")
        }
    }

    private func consume(_ chunk: String) {
        output += chunk
        while let end = output.firstIndex(of: "\n") {
            let line = String(output[..<end])
            output.removeSubrange(...end)
            guard line.hasPrefix("READY "), let port = Int(line.dropFirst(6)), (1...65535).contains(port) else { continue }
            guard let url = URL(string: "http://127.0.0.1:\(port)/") else { continue }
            baseURL = url
            webView.load(URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData))
        }
        if output.count > 10000 { output = "" }
    }

    @objc private func reloadPage() {
        if baseURL != nil { webView.reload(); return }
        if let process = backend, process.isRunning { process.terminate(); return }
        showStatus("正在重新啟動…")
        startBackend()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
    func applicationWillTerminate(_ notification: Notification) {
        shuttingDown = true
        if let process = backend, process.isRunning { process.terminate() }
    }

    private func isExternalLink(_ url: URL) -> Bool {
        url.scheme == "tg" || (url.scheme == "https" && ["t.me", "my.telegram.org"].contains(url.host ?? ""))
    }
    private func openExternalLink(_ url: URL) {
        // The official API setup page still opens in the browser; messages go straight to Telegram.
        if url.host == "my.telegram.org" && url.scheme == "https" { NSWorkspace.shared.open(url); return }
        guard let nativeURL = telegramMessageURL(url) else { showLinkError("無法辨識 Telegram 訊息連結。"); return }
        guard let telegram = NSWorkspace.shared.urlForApplication(toOpen: nativeURL) else { showLinkError("找不到已安裝的 Telegram App。請先安裝或啟動 Telegram。"); return }
        let configuration = NSWorkspace.OpenConfiguration()
        configuration.activates = true
        NSWorkspace.shared.open([nativeURL], withApplicationAt: telegram, configuration: configuration) { [weak self] _, error in
            if error != nil { DispatchQueue.main.async { self?.showLinkError("無法開啟 Telegram 訊息，請確認 Telegram App 已安裝並登入。") } }
        }
    }
    private func showLinkError(_ message: String) {
        let alert = NSAlert()
        alert.messageText = message
        alert.alertStyle = .warning
        alert.beginSheetModal(for: window)
    }
    private func isLocal(_ url: URL) -> Bool {
        url.scheme == "http" && url.host == "127.0.0.1" && url.port == baseURL?.port
    }
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else { decisionHandler(.cancel); return }
        if action.shouldPerformDownload || url.scheme == "blob" {
            decisionHandler(.download)
        } else if isLocal(url) || url.scheme == "about" {
            decisionHandler(.allow)
        } else if isExternalLink(url) && (action.navigationType == .linkActivated || action.targetFrame == nil) {
            openExternalLink(url)
            decisionHandler(.cancel)
        } else {
            decisionHandler(.cancel)
        }
    }
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration, for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = action.request.url, isExternalLink(url) { openExternalLink(url) }
        return nil
    }
    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) { download.delegate = self }
    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) { download.delegate = self }
    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String, completionHandler: @escaping (URL?) -> Void) {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = suggestedFilename
        panel.canCreateDirectories = true
        panel.beginSheetModal(for: window) { result in completionHandler(result == .OK ? panel.url : nil) }
    }
    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        let alert = NSAlert(); alert.messageText = "無法儲存 CSV"; alert.informativeText = error.localizedDescription; alert.beginSheetModal(for: window)
    }
    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        if baseURL != nil { webView.reload() }
    }
}

@main
struct Launcher {
    static func main() {
        let application = NSApplication.shared
        let delegate = RankingsApp()
        application.delegate = delegate
        application.setActivationPolicy(.regular)
        application.run()
    }
}
