import AppKit
import Foundation

@main
struct VerifyTelegramOpen {
    static func main() {
        let source = URL(string: "https://t.me/funghikunn/2490")!
        guard let link = telegramMessageURL(source), let handler = NSWorkspace.shared.urlForApplication(toOpen: link) else { fatalError("No native Telegram handler") }
        let config = NSWorkspace.OpenConfiguration()
        config.activates = true
        var done = false
        var success = false
        NSWorkspace.shared.open([link], withApplicationAt: handler, configuration: config) { app, error in
            DispatchQueue.main.async {
                print("URI scheme:", link.scheme ?? "unknown")
                print("Handler:", handler.path)
                print("Running bundle:", app?.bundleIdentifier ?? "unknown")
                if let error = error { print("Error:", error.localizedDescription) }
                success = error == nil && app?.bundleURL?.lastPathComponent == "Telegram.app"
                done = true
            }
        }
        let deadline = Date().addingTimeInterval(15)
        while !done && Date() < deadline { RunLoop.main.run(until: Date().addingTimeInterval(0.1)) }
        if !success { exit(1) }
    }
}
