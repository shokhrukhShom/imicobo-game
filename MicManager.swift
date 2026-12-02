import Foundation
import Combine
import SwiftUI
import WebRTC
import AVFoundation
import MediaPlayer

/// iMicobo — turns the iPhone into a wireless microphone for any screen
/// running the browser receiver, on the same Wi-Fi OR over the internet.
@MainActor
final class MicManager: NSObject, ObservableObject {

    enum Phase: Equatable {
        case idle
        case scanning           // camera open, looking for the QR
        case searching          // locating the relay (LAN scan / saved host)
        case enterCode          // user types the code shown on the screen
        case connecting
        case live
        case failed(String)
    }

    @Published var phase: Phase = .idle
    @Published var muted = false {
        didSet { audioTrack?.isEnabled = !muted; sendEffects(); updateNowPlaying() }
    }
    @Published var relayHost = ""          // "10.0.0.23:8080"  OR  "imicobo.com"
    @Published var codeError: String? = nil
    private var roomCode = ""              // the code the user typed
    private var micID = "1"               // this phone's slot in the room (multi-mic)

    /// Effect knobs. Every change is pushed to the browser over the data channel,
    /// which does the actual DSP (Web Audio) — the phone is just the control surface.
    @Published var fx = Effects.clean { didSet { sendEffects() } }

    /// This singer's own level (0…1, 0.5 = unity). Shown as a slider in Effects
    /// and mirrored on the screen's roster. Per-mic, so it is NOT part of `fx`
    /// (those effects are shared by everyone on the screen).
    @Published var volume: Double = 0.5 { didSet { sendEffects() } }

    /// Optional display name shown on the screen's roster (e.g. "Alex").
    @AppStorage("singerName") var singerName = ""

    /// Remembered relay — tried first so repeat sessions connect instantly.
    @AppStorage("savedRelay") private var savedRelay = ""
    /// Last code that worked — prefilled next time for one-tap reconnect.
    @AppStorage("lastCode") private var lastCode = ""

    /// The product's cloud relay. The "Enter code" path always talks to this —
    /// no LAN scan (that only made sense when the screen was a laptop on Wi-Fi).
    static let cloudHost = "imicobo.com"

    private var factory: RTCPeerConnectionFactory!
    private var pc: RTCPeerConnection?
    private var audioTrack: RTCAudioTrack?
    private var fxChannel: RTCDataChannel?
    private var pollTask: Task<Void, Never>?
    private var offerPublished = false

    private let config: RTCConfiguration = {
        let c = RTCConfiguration()
        // STUN lets the two peers discover their public addresses so the call
        // works across networks, not just one LAN. (Add a TURN server here too
        // if you need to punch through strict/cellular NATs.)
        c.iceServers = [ RTCIceServer(urlStrings: ["stun:stun.l.google.com:19302"]) ]
        c.sdpSemantics = .unifiedPlan
        return c
    }()

    override init() {
        super.init()
        RTCInitializeSSL()
        factory = RTCPeerConnectionFactory(
            encoderFactory: RTCDefaultVideoEncoderFactory(),
            decoderFactory: RTCDefaultVideoDecoderFactory())
        configureAudioSession()
        setupRemoteCommands()
    }

    // MARK: - Lock screen / Control Center mute
    /// Maps the media transport to the mic: Pause = muted, Play = live. Because
    /// the app keeps running with the screen off, you can toggle your mic from
    /// the lock screen or Control Center without unlocking.
    private func setupRemoteCommands() {
        let c = MPRemoteCommandCenter.shared()
        c.playCommand.isEnabled = true
        c.pauseCommand.isEnabled = true
        c.togglePlayPauseCommand.isEnabled = true
        c.nextTrackCommand.isEnabled = false
        c.previousTrackCommand.isEnabled = false
        c.playCommand.addTarget  { [weak self] _ in self?.remoteSet(false); return .success }
        c.pauseCommand.addTarget { [weak self] _ in self?.remoteSet(true);  return .success }
        c.togglePlayPauseCommand.addTarget { [weak self] _ in self?.remoteToggle(); return .success }
    }
    nonisolated private func remoteSet(_ value: Bool) { Task { @MainActor in self.muted = value } }
    nonisolated private func remoteToggle()          { Task { @MainActor in self.muted.toggle() } }

    private func updateNowPlaying() {
        guard phase == .live else { clearNowPlaying(); return }
        MPNowPlayingInfoCenter.default().nowPlayingInfo = [
            MPMediaItemPropertyTitle:  muted ? "Muted" : "Live — you're on the screen",
            MPMediaItemPropertyArtist: "iMicobo",
            MPNowPlayingInfoPropertyPlaybackRate:        muted ? 0.0 : 1.0,
            MPNowPlayingInfoPropertyDefaultPlaybackRate: 1.0
        ]
    }
    private func clearNowPlaying() { MPNowPlayingInfoCenter.default().nowPlayingInfo = nil }

    // MARK: - URL scheme
    /// A LAN host carries a port ("10.0.0.5:8080") → plain http.
    /// A public host is a bare domain ("imicobo.com") → https (served by Caddy).
    private func base(_ host: String) -> String {
        host.contains(":") ? "http://\(host)" : "https://\(host)"
    }

    // MARK: - Audio session (also what keeps the mic alive with the screen off)
    private func configureAudioSession() {
        let s = RTCAudioSession.sharedInstance()
        s.lockForConfiguration()
        do {
            try s.setCategory(.playAndRecord, mode: .default,
                              options: [.defaultToSpeaker, .allowBluetooth])
            try s.setPreferredSampleRate(48000)
            try s.setPreferredIOBufferDuration(0.005)
            try s.setActive(true)
        } catch { print("audio session:", error) }
        s.unlockForConfiguration()
    }

    // MARK: - 1. Enter-code path — straight to the cloud relay, no LAN scan.
    func findAndPair() {
        relayHost = Self.cloudHost
        codeError = nil
        phase = .enterCode
    }

    private func scanForRelay() {
        Discovery.findRelay { [weak self] host in
            guard let self else { return }
            Task { @MainActor in
                guard let host else {
                    self.phase = .failed("No screen found. Open iMicobo in a browser on this Wi-Fi.")
                    return
                }
                self.savedRelay = host
                self.relayHost = host
                self.phase = .enterCode
            }
        }
    }

    private func ping(_ host: String) async -> Bool {
        guard let url = URL(string: "\(base(host))/ping") else { return false }
        var req = URLRequest(url: url); req.timeoutInterval = 1.5
        guard let (data, _) = try? await URLSession.shared.data(for: req),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { return false }
        return obj["app"] as? String == "imicobo"
    }

    // MARK: - 1b. QR path — the code carries the host, so we skip discovery
    func startScanning() { phase = .scanning }

    /// Handle a scanned QR. Two formats are accepted:
    ///   NEW:    https://imicobo.com/j?c=<code>   (always the cloud relay)
    ///   LEGACY: imicobo://pair?h=<host>&c=<code>
    func handleScan(_ raw: String) {
        if let comps = URLComponents(string: raw),
           comps.scheme == "https" || comps.scheme == "http",
           comps.path == "/j",
           let code = comps.queryItems?.first(where: { $0.name == "c" })?.value,
           !code.isEmpty {
            relayHost = Self.cloudHost
            savedRelay = Self.cloudHost
            submit(code: code)
            return
        }
        if let comps = URLComponents(string: raw),
           comps.scheme == "imicobo",
           let host = comps.queryItems?.first(where: { $0.name == "h" })?.value,
           let code = comps.queryItems?.first(where: { $0.name == "c" })?.value,
           !host.isEmpty, !code.isEmpty {
            relayHost = host
            savedRelay = host
            submit(code: code)
            return
        }
        phase = .failed("That doesn't look like an iMicobo code.")
    }

    /// Universal Link opened from the system Camera or Safari:
    /// https://imicobo.com/j?c=<code>  → connect straight away.
    func handleUniversalLink(_ url: URL) {
        guard let comps = URLComponents(url: url, resolvingAgainstBaseURL: false),
              comps.path == "/j",
              let code = comps.queryItems?.first(where: { $0.name == "c" })?.value,
              !code.isEmpty else { return }
        relayHost = Self.cloudHost
        savedRelay = Self.cloudHost
        if case .live = phase { cancel() }      // drop any current mic first
        submit(code: code)
    }

    // MARK: - 2. User types the code shown on the screen
    func submit(code: String) {
        let c = code.trimmingCharacters(in: .whitespacesAndNewlines)
        codeError = nil
        let name = singerName.trimmingCharacters(in: .whitespacesAndNewlines)
        let nameQ = name.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? ""
        Task {
            guard let url = URL(string: "\(base(relayHost))/join?code=\(c)&name=\(nameQ)") else { return }
            var req = URLRequest(url: url)
            req.httpMethod = "POST"
            guard let (data, resp) = try? await URLSession.shared.data(for: req),
                  let http = resp as? HTTPURLResponse else {
                codeError = "Couldn't reach the screen."
                phase = .enterCode
                return
            }
            let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
            if http.statusCode != 200 {
                codeError = (obj?["error"] as? String) ?? "That code isn't valid."
                phase = .enterCode          // never strand the user on a spinner
                return
            }
            // New multi-mic relay returns our slot; an older single-mic relay
            // doesn't (then we fall back to slot "1"). Harmless either way.
            micID = (obj?["mic"] as? String) ?? "1"
            roomCode = c
            lastCode = c
            phase = .connecting
            await startCall()
        }
    }

    func cancel() {
        if !roomCode.isEmpty {
            // &mic frees just this slot on the multi-mic relay; the single-mic
            // relay ignores it and drops the room. Others are unaffected either way.
            Task { [roomCode, micID] in _ = try? await post("/cancel?code=\(roomCode)&mic=\(micID)", body: nil) }
        }
        teardown()
        roomCode = ""
        phase = .idle
    }

    // MARK: - 4. WebRTC: send the offer, wait for the browser's answer
    private func startCall() async {
        guard let pc = factory.peerConnection(
            with: config,
            constraints: RTCMediaConstraints(mandatoryConstraints: nil, optionalConstraints: nil),
            delegate: self) else {
            phase = .failed("Couldn't start audio"); return
        }
        self.pc = pc
        offerPublished = false

        let constraints = RTCMediaConstraints(mandatoryConstraints: [
            "googEchoCancellation": "false",
            "googNoiseSuppression": "false",
            "googAutoGainControl":  "true",
            "googHighpassFilter":   "false"
        ], optionalConstraints: nil)

        // Re-assert the audio session right before capture starts. On some devices /
        // newer iOS, the session set up at launch gets reset before the call, so the
        // mic engine would otherwise start on a dead input (connects, but silent).
        configureAudioSession()

        let source = factory.audioSource(with: constraints)
        let track = factory.audioTrack(with: source, trackId: "mic0")
        track.isEnabled = !muted
        audioTrack = track
        pc.add(track, streamIds: ["mic"])

        let cfg = RTCDataChannelConfiguration()
        cfg.isOrdered = true
        fxChannel = pc.dataChannel(forLabel: "fx", configuration: cfg)
        fxChannel?.delegate = self

        pc.offer(for: RTCMediaConstraints(mandatoryConstraints: nil, optionalConstraints: nil)) {
            [weak self] sdp, _ in
            guard let self, let sdp else { return }
            let tuned = RTCSessionDescription(type: sdp.type, sdp: Self.opus10ms(sdp.sdp))
            self.pc?.setLocalDescription(tuned) { [weak self] _ in
                guard let self else { return }
                Task { @MainActor in
                    try? await Task.sleep(nanoseconds: 2_000_000_000)
                    self.publishOffer()
                }
            }
        }
    }

    /// Send the offer to the relay. Idempotent — whichever fires first
    /// (ICE-complete or the 2s cap) wins; the other is a no-op.
    private func publishOffer() {
        guard !offerPublished, let local = pc?.localDescription else { return }
        offerPublished = true
        Task { [roomCode, micID] in
            _ = try? await post("/offer?code=\(roomCode)&mic=\(micID)", body: encode(local))
            setBitrate(256)
            await awaitAnswer()
        }
    }

    private func awaitAnswer() async {
        for _ in 0..<60 {
            if case .live = phase { return }
            if let url = URL(string: "\(base(relayHost))/answer?code=\(roomCode)&mic=\(micID)"),
               let (data, _) = try? await URLSession.shared.data(from: url),
               let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               let sdpStr = obj["sdp"] as? String,
               let answer = decode(sdpStr) {
                pc?.setRemoteDescription(answer) { _ in }
                return
            }
            try? await Task.sleep(nanoseconds: 500_000_000)
        }
        phase = .failed("The screen never answered.")
    }

    /// Push knob positions + mute + this singer's volume to the browser.
    func sendEffects() {
        guard let ch = fxChannel, ch.readyState == .open,
              var obj = try? JSONSerialization.jsonObject(
                  with: JSONEncoder().encode(fx)) as? [String: Any] else { return }
        obj["muted"] = muted
        obj["volume"] = volume
        guard let data = try? JSONSerialization.data(withJSONObject: obj) else { return }
        ch.sendData(RTCDataBuffer(data: data, isBinary: false))
    }

    func apply(preset: Effects.Preset) { fx = preset.values }

    private func setBitrate(_ kbps: Int) {
        guard let sender = pc?.senders.first(where: { $0.track?.kind == "audio" }) else { return }
        let p = sender.parameters
        for e in p.encodings {
            e.maxBitrateBps = NSNumber(value: kbps * 1000)
            e.networkPriority = .high     // DSCP EF → router's low-latency Voice queue
        }
        sender.parameters = p
    }

    private func teardown() {
        pollTask?.cancel()
        offerPublished = false
        micID = "1"
        clearNowPlaying()
        fxChannel?.close(); fxChannel = nil
        pc?.close(); pc = nil; audioTrack = nil
    }

    // MARK: - helpers
    private func post(_ path: String, body: String?) async throws -> Data {
        guard let url = URL(string: "\(base(relayHost))\(path)") else { return Data() }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body?.data(using: .utf8)
        let (data, _) = try await URLSession.shared.data(for: req)
        return data
    }

    /// Ask Opus for 10ms frames instead of the 20ms default.
    private static func opus10ms(_ sdp: String) -> String {
        guard let r = sdp.range(of: #"a=rtpmap:(\d+) opus"#, options: .regularExpression)
        else { return sdp }
        let pt = String(sdp[r]).replacingOccurrences(of: "a=rtpmap:", with: "")
            .components(separatedBy: " ").first ?? ""
        guard !pt.isEmpty else { return sdp }
        var out: [String] = []
        for line in sdp.components(separatedBy: "\r\n") {
            if line.hasPrefix("a=fmtp:\(pt) ") {
                var l = line
                if !l.contains("minptime=")    { l += ";minptime=10" }
                if !l.contains("useinbandfec=") { l += ";useinbandfec=1" }
                out.append(l); out.append("a=ptime:10")
            } else { out.append(line) }
        }
        return out.joined(separator: "\r\n")
    }

    private struct SDPJSON: Codable { let type: String; let sdp: String }

    private func encode(_ d: RTCSessionDescription) -> String {
        let t = d.type == .offer ? "offer" : "answer"
        let data = try? JSONEncoder().encode(SDPJSON(type: t, sdp: d.sdp))
        return data.flatMap { String(data: $0, encoding: .utf8) } ?? ""
    }

    private func decode(_ s: String) -> RTCSessionDescription? {
        guard let data = s.data(using: .utf8),
              let j = try? JSONDecoder().decode(SDPJSON.self, from: data) else { return nil }
        return RTCSessionDescription(type: j.type == "offer" ? .offer : .answer, sdp: j.sdp)
    }
}

extension MicManager: RTCPeerConnectionDelegate {
    nonisolated func peerConnection(_ pc: RTCPeerConnection, didChange s: RTCIceGatheringState) {
        if s == .complete { Task { @MainActor in self.publishOffer() } }
    }
    nonisolated func peerConnection(_ pc: RTCPeerConnection, didChange s: RTCIceConnectionState) {
        Task { @MainActor in
            switch s {
            case .connected, .completed:
                self.configureAudioSession()   // make sure the mic engine is on a live input
                self.phase = .live; self.updateNowPlaying()
            case .failed:                self.phase = .failed("Connection lost")
            default: break
            }
        }
    }
    nonisolated func peerConnection(_ p: RTCPeerConnection, didChange s: RTCSignalingState) {}
    nonisolated func peerConnection(_ p: RTCPeerConnection, didAdd s: RTCMediaStream) {}
    nonisolated func peerConnection(_ p: RTCPeerConnection, didRemove s: RTCMediaStream) {}
    nonisolated func peerConnectionShouldNegotiate(_ p: RTCPeerConnection) {}
    nonisolated func peerConnection(_ p: RTCPeerConnection, didGenerate c: RTCIceCandidate) {}
    nonisolated func peerConnection(_ p: RTCPeerConnection, didRemove c: [RTCIceCandidate]) {}
    nonisolated func peerConnection(_ p: RTCPeerConnection, didOpen d: RTCDataChannel) {}
}

extension MicManager: RTCDataChannelDelegate {
    nonisolated func dataChannelDidChangeState(_ ch: RTCDataChannel) {
        if ch.readyState == .open {
            Task { @MainActor in self.sendEffects() }
        }
    }
    nonisolated func dataChannel(_ ch: RTCDataChannel, didReceiveMessageWith buffer: RTCDataBuffer) {}
}
