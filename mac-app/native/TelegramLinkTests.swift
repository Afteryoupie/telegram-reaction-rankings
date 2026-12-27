import Foundation

@main
struct LinkTests {
    static func main() {
        let examples = [
            ("https://t.me/funghikunn/2490", "tg://resolve?domain=funghikunn&post=2490"),
            ("https://t.me/c/1688003518/207166", "tg://privatepost?channel=1688003518&post=207166"),
            ("https://t.me/c/1688003518/12/207166?single&t=20", "tg://privatepost?channel=1688003518&post=207166&single&t=20&thread=12"),
            ("https://t.me/s/TelegramTips/100?comment=4", "tg://resolve?domain=TelegramTips&post=100&comment=4"),
            ("tg://openmessage?chat_id=123&message_id=456", "tg://openmessage?chat_id=123&message_id=456"),
        ]
        for (source, expected) in examples {
            let actual = telegramMessageURL(URL(string: source)!)?.absoluteString
            precondition(actual == expected, "Expected \(expected), received \(actual ?? "nil")")
        }
        for invalid in ["https://t.me/joinchat/abc", "https://t.me/c/-100123/42", "https://example.org/test/123", "https://t.me/c/123/0"] {
            precondition(telegramMessageURL(URL(string: invalid)!) == nil)
        }
        print("9 Telegram native link tests passed")
    }
}
