import SwiftUI

struct EffectsView: View {
    @ObservedObject var mic: MicManager
    @Environment(\.dismiss) private var dismiss
    @State private var showAdvanced = false

    var body: some View {
        NavigationStack {
            Form {
                Section("Presets") {
                    LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible())], spacing: 10) {
                        ForEach(Effects.Preset.allCases) { p in
                            Button { mic.apply(preset: p) } label: {
                                VStack(spacing: 6) {
                                    Image(systemName: p.icon).font(.title3)
                                    Text(p.rawValue).font(.caption).bold()
                                }
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 14)
                                .background(isActive(p) ? Color.mint.opacity(0.22) : Color.gray.opacity(0.12))
                                .foregroundStyle(isActive(p) ? Color.mint : Color.primary)
                                .clipShape(RoundedRectangle(cornerRadius: 12))
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    .padding(.vertical, 4)
                }

                Section("My volume") {
                    knob("Volume", value: $mic.volume, icon: "speaker.wave.2.fill")
                    Text("Just your mic. The screen host can also adjust it.")
                        .font(.caption2).foregroundStyle(.secondary)
                }

                Section("Effects (shared by everyone)") {
                    knob("Reverb", value: $mic.fx.reverb, icon: "waveform.path.ecg")
                    knob("Echo",   value: $mic.fx.echo,   icon: "arrow.triangle.2.circlepath")
                }

                Section("Tone") {
                    knob("Bass",   value: $mic.fx.bass,   icon: "dial.low")
                    knob("Mid",    value: $mic.fx.mid,    icon: "dial.medium")
                    knob("Treble", value: $mic.fx.treble, icon: "dial.high")
                    Text("Center = flat. Left cuts, right boosts.")
                        .font(.caption2).foregroundStyle(.secondary)
                }

                Section {
                    DisclosureGroup("Advanced", isExpanded: $showAdvanced) {
                        knob("Room size",     value: $mic.fx.reverbSize, icon: "square.resize")
                        knob("Echo delay",    value: $mic.fx.echoTime,   icon: "clock")
                        knob("Echo repeats",  value: $mic.fx.echoFeed,   icon: "repeat")
                        Toggle("Auto-level (compressor)", isOn: $mic.fx.compress)
                            .tint(.mint)
                    }
                }

                Section {
                    Button("Reset to clean") { mic.apply(preset: .clean) }
                }

                Section {
                    Text("Effects are applied on the screen, not the phone — so they add almost no delay to your voice.")
                        .font(.caption).foregroundStyle(.secondary)
                }
            }
            .navigationTitle("Audio Effects")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .confirmationAction) {
                Button("Done") { dismiss() } } }
        }
    }

    private func isActive(_ p: Effects.Preset) -> Bool { mic.fx == p.values }

    private func knob(_ title: String, value: Binding<Double>, icon: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack {
                Label(title, systemImage: icon).font(.subheadline)
                Spacer()
                Text("\(Int(value.wrappedValue * 100))")
                    .font(.caption.monospacedDigit()).foregroundStyle(.secondary)
            }
            Slider(value: value, in: 0...1).tint(.mint)
        }
        .padding(.vertical, 2)
    }
}
