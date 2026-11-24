import AppKit
import UserNotifications

@main
final class GoodfindNotify: NSObject, NSApplicationDelegate {
    private var titleText = "Goodfind"
    private var messageText = ""

    static func main() {
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        let delegate = GoodfindNotify()
        app.delegate = delegate
        app.run()
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        let args = Array(CommandLine.arguments.dropFirst())
        guard args.count >= 2 else {
            if let appURL = URL(string: "http://127.0.0.1:8765") {
                NSWorkspace.shared.open(appURL)
            }
            finish()
            return
        }
        titleText = String(args[0].prefix(100))
        messageText = String(args[1].prefix(180))

        let center = UNUserNotificationCenter.current()
        center.getNotificationSettings { settings in
            switch settings.authorizationStatus {
            case .authorized, .provisional, .ephemeral:
                self.deliver(using: center)
            case .notDetermined:
                center.requestAuthorization(options: [.alert, .sound]) { allowed, _ in
                    if allowed {
                        self.deliver(using: center)
                    } else {
                        self.finish()
                    }
                }
            default:
                self.finish()
            }
        }
    }

    private func deliver(using center: UNUserNotificationCenter) {
        let content = UNMutableNotificationContent()
        content.title = titleText
        content.body = messageText
        content.sound = .default
        let request = UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil)
        center.add(request) { _ in self.finish() }
    }

    private func finish() {
        DispatchQueue.main.async { NSApplication.shared.terminate(nil) }
    }
}
