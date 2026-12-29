import EventKit
import Foundation

struct Busy: Encodable {
    let start: Date
    let end: Date
}

@available(macOS 14, *)
@main enum CalendarReader {
    static func main() async throws {
        let args = CommandLine.arguments
        let store = EKEventStore()
        if args.count == 2 && args[1] == "authorize" {
            guard try await store.requestFullAccessToEvents() else { exit(77) }
            print("Kalendertilgang er gitt.")
            return
        }
        guard args.count == 4, args[1] == "busy",
              let lower = Double(args[2]), let upper = Double(args[3]),
              lower < upper, upper - lower <= 367 * 86400 else { exit(64) }
        guard EKEventStore.authorizationStatus(for: .event) == .fullAccess else { exit(77) }
        let predicate = store.predicateForEvents(withStart: Date(timeIntervalSince1970: lower),
                                                end: Date(timeIntervalSince1970: upper), calendars: nil)
        let intervals = store.events(matching: predicate).compactMap { event -> Busy? in
            guard event.status != .canceled, event.availability != .free,
                  event.calendarItemExternalIdentifier?.hasSuffix("@spond-assistant.local") != true,
                  event.attendees?.contains(where: { $0.isCurrentUser && $0.participantStatus == .declined }) != true,
                  let start = event.startDate, let end = event.endDate, end > start else { return nil }
            return Busy(start: start, end: end)
        }
        let encoder = JSONEncoder()
        encoder.dateEncodingStrategy = .iso8601
        FileHandle.standardOutput.write(try encoder.encode(intervals))
    }
}
