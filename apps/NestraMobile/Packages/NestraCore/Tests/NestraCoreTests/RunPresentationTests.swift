import Foundation
import Testing
@testable import NestraCore

struct RunPresentationTests {
    private func detail(_ hint: String? = nil, used: Int = 0) throws -> RunDetail {
        let extra = hint.map { ",\"presentation\":" + $0 } ?? ""
        return try JSONDecoder().decode(RunDetail.self, from: Data("""
            {"run_key":"garden","run_id":"spring","goal":"Plant bulbs","status":"READY","is_running":false,
             "milestones_total":3,"milestones_done":1,"milestones":[{"id":"M1","title":"Choose bulbs"}],
             "sessions_used":\(used),"sessions_limit":5,"wall_used_s":42.8,"wall_limit_s":300,"evidence":{}\(extra)}
            """.utf8))
    }

    @Test func validatesWholeHintWithoutInvalidatingTheTask() throws {
        for hint: String? in [
            nil, "null", "true", "[]", "{}", #"{"sections":["progress"]}"#,
            #"{"schema":1,"sections":[]}"#, #"{"schema":1,"sections":"progress"}"#,
            #"{"schema":true,"sections":["progress"]}"#, #"{"schema":"1","sections":["progress"]}"#,
            #"{"schema":2,"sections":["progress"]}"#, #"{"schema":1,"sections":["progress","progress"]}"#,
            #"{"schema":1,"sections":["progress","actions"]}"#,
            #"{"schema":1,"sections":["duration","sessions","progress","milestones","sessions"]}"#,
            #"{"schema":1,"sections":["duration",{"type":"link","url":"file:///tmp"}]}"#,
            #"{"schema":1,"sections":["sessions"],"command":"start"}"#,
            #"{"schema":1,"sections":["sessions"],"status":"APPROVED"}"#
        ] {
            let run = try detail(hint)
            #expect(run.presentation == nil, "Unexpected acceptance of \(hint ?? "absent")")
            #expect(run.status == "READY")
            #expect(run.isExplicitlyReadyForInitialStart)
        }
    }

    @Test func usesOnlyTaskFactsAndPreservesWireOrder() throws {
        let run = try detail(#"{"schema":1,"sections":["duration","progress","milestones","sessions"]}"#, used: 2)
        let values = RunCardValues(run)
        #expect(values.sections == [.duration, .progress, .milestones, .sessions])
        #expect(values.sessions == "2 / 5")
        #expect(values.duration == "42 s / 300 s")
        #expect(values.done == 1 && values.total == 3)
        #expect(values.milestone == "Choose bulbs")
        let restored = try JSONDecoder().decode(RunDetail.self, from: JSONEncoder().encode(run))
        #expect(restored.presentation == run.presentation)
    }

    @Test func freezesOnlyLayoutUntilNextVisit() throws {
        let old = try detail()
        let first = try detail(#"{"schema":1,"sections":["sessions"]}"#)
        let changed = try detail(#"{"schema":1,"sections":["duration","sessions"]}"#, used: 1)
        var legacyVisit = RunCardVisit()
        legacyVisit.receive(old)
        legacyVisit.receive(first)
        #expect(legacyVisit.sections.isEmpty)
        var visit = RunCardVisit()
        visit.receive(first)
        visit.receive(changed)
        #expect(visit.sections == [.sessions])
        #expect(RunCardValues(changed).sessions == "1 / 5")
        visit.receive(old)
        #expect(visit.sections == [.sessions])
        var next = RunCardVisit()
        next.receive(changed)
        #expect(next.sections == [.duration, .sessions])
    }
}
