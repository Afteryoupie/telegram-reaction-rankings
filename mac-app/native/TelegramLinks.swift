import Foundation

/// Convert the message URLs stored in the history cache to Telegram's native URI format.
func telegramMessageURL(_ url: URL) -> URL? {
    if url.scheme?.lowercased() == "tg" { return url }
    guard url.scheme?.lowercased() == "https", url.host?.lowercased() == "t.me" else { return nil }
    var parts = url.pathComponents.filter { $0 != "/" }
    if parts.first == "s" { parts.removeFirst() }
    guard let first = parts.first else { return nil }
    func positiveInteger(_ value: String) -> Bool {
        !value.isEmpty && value.utf8.allSatisfy { (48...57).contains($0) } && (Int64(value) ?? 0) > 0
    }
    var native = URLComponents()
    native.scheme = "tg"
    var items: [URLQueryItem] = []
    var thread: String?
    if first == "c" {
        guard (3...4).contains(parts.count), positiveInteger(parts[1]), let post = parts.last, positiveInteger(post) else { return nil }
        native.host = "privatepost"
        items = [URLQueryItem(name: "channel", value: parts[1]), URLQueryItem(name: "post", value: post)]
        if parts.count == 4 { guard positiveInteger(parts[2]) else { return nil }; thread = parts[2] }
    } else {
        guard (2...3).contains(parts.count), first.range(of: "^[A-Za-z0-9_]+$", options: .regularExpression) != nil,
              let post = parts.last, positiveInteger(post) else { return nil }
        native.host = "resolve"
        items = [URLQueryItem(name: "domain", value: first), URLQueryItem(name: "post", value: post)]
        if parts.count == 3 { guard positiveInteger(parts[1]) else { return nil }; thread = parts[1] }
    }
    let allowed = Set(["single", "thread", "comment", "t", "task", "option"])
    let existing = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems ?? []
    items += existing.filter { allowed.contains($0.name) && !(thread != nil && $0.name == "thread") }
    if let thread = thread { items.append(URLQueryItem(name: "thread", value: thread)) }
    native.queryItems = items
    return native.url
}
