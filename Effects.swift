import Foundation

/// Effect knob positions. All 0…1 (the browser scales them to real dB/seconds),
/// so the phone stays a simple control surface and the DSP lives on the receiver.
/// Shared effects (reverb/echo/tone) — applied to all mics on the screen.
/// Volume is NOT here: it's per-singer and lives on MicManager.volume.
struct Effects: Codable, Equatable {
    var reverb: Double     = 0.0
    var reverbSize: Double = 0.4
    var echo: Double       = 0.0
    var echoTime: Double   = 0.3
    var echoFeed: Double   = 0.35
    var bass: Double       = 0.5   // 0.5 = flat
    var mid: Double        = 0.5
    var treble: Double     = 0.5
    var compress: Bool     = true

    static let clean = Effects()

    static let karaoke = Effects(
        reverb: 0.35, reverbSize: 0.5,
        echo: 0.12, echoTime: 0.28, echoFeed: 0.25,
        bass: 0.45, mid: 0.5, treble: 0.62, compress: true)

    static let speech = Effects(
        reverb: 0.0, reverbSize: 0.3,
        echo: 0.0, echoTime: 0.3, echoFeed: 0.3,
        bass: 0.4, mid: 0.58, treble: 0.55, compress: true)

    static let bigRoom = Effects(
        reverb: 0.65, reverbSize: 0.85,
        echo: 0.2, echoTime: 0.42, echoFeed: 0.4,
        bass: 0.5, mid: 0.48, treble: 0.58, compress: true)

    enum Preset: String, CaseIterable, Identifiable {
        case clean = "Clean", karaoke = "Karaoke", speech = "Speech", bigRoom = "Big Room"
        var id: String { rawValue }
        var values: Effects {
            switch self {
            case .clean:   return .clean
            case .karaoke: return .karaoke
            case .speech:  return .speech
            case .bigRoom: return .bigRoom
            }
        }
        var icon: String {
            switch self {
            case .clean:   return "waveform"
            case .karaoke: return "music.mic"
            case .speech:  return "text.bubble"
            case .bigRoom: return "building.columns"
            }
        }
    }
}
