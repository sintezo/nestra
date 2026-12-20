import NestraCore
import SwiftUI

struct PerformanceExportView: View {
    let polish: Bool
    var monitor: AppPerformanceMonitor = .shared

    @State private var variant: PerformanceVariant = .candidate
    @State private var order: PerformancePairOrder = .ab
    @State private var datasetSplit: PerformanceDatasetSplit = .holdout
    @State private var datasetId: String = "ios-release-holdout-v1"
    @State private var networkProfile: String = ""
    @State private var firstPair = "1"
    @State private var artifact: PhysicalPerfExportArtifact?
    @State private var exportError: String?
    @State private var refreshTick = 0

    private var environment: PerformanceRuntimeEnvironment {
        _ = refreshTick
        return monitor.runtimeEnvironment
    }

    private var physicalObservations: [RecordedPerformanceObservation] {
        _ = refreshTick
        return monitor.physicalReleaseObservations()
    }

    private var nonPhysicalObservations: [RecordedPerformanceObservation] {
        _ = refreshTick
        return monitor.nonPhysicalObservations()
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                provenanceCard
                separationCountsCard
                exportOptionsCard
                exportActionsCard
                if let exportError {
                    Label(exportError, systemImage: "exclamationmark.triangle.fill")
                        .font(.footnote)
                        .foregroundStyle(NestraTheme.rose)
                        .nestraCard()
                        .accessibilityIdentifier("perf-export-error-banner")
                }
                if let artifact {
                    exportedArtifactCard(artifact)
                }
            }
            .padding(.horizontal, 18)
            .padding(.vertical, 16)
            .frame(maxWidth: 760)
            .frame(maxWidth: .infinity)
        }
        .background(NestraTheme.canvas.ignoresSafeArea())
        .foregroundStyle(NestraTheme.ink)
        .navigationTitle(polish ? "Eksport pomiarów" : "Performance Export")
        .navigationBarTitleDisplayMode(.inline)
    }

    private var provenanceCard: some View {
        let eligible = environment.isPhysicalRelease
        let tint: Color = eligible ? NestraTheme.emerald : NestraTheme.amber
        return VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Image(systemName: eligible ? "iphone.radiowaves.left.and.right" : "exclamationmark.shield.fill")
                    .foregroundStyle(tint)
                    .accessibilityHidden(true)
                Text(eligible
                     ? (polish ? "Fizyczny iPhone · Release" : "Physical iPhone · Release")
                     : (polish ? "Środowisko niefizyczne / Debug" : "Non-physical / Debug runtime"))
                    .font(.headline)
                    .foregroundStyle(tint)
                Spacer(minLength: 4)
                Text(polish ? "Offline" : "Offline")
                    .font(.caption2.weight(.semibold))
                    .padding(.horizontal, 8)
                    .padding(.vertical, 4)
                    .background(NestraTheme.secondarySurface, in: Capsule())
            }

            VStack(alignment: .leading, spacing: 4) {
                provenanceRow(polish ? "Źródło" : "Source", value: environment.source.rawValue)
                provenanceRow(polish ? "Kompilacja" : "Build", value: environment.buildConfig.rawValue)
                provenanceRow(polish ? "Urządzenie" : "Device", value: environment.device)
                provenanceRow(polish ? "System" : "OS", value: environment.osVersion)
            }
            .font(.caption.monospaced())

            Text(eligible
                 ? (polish
                    ? "Pomiary Release z tego urządzenia są gotowe do jawnego eksportu offline dla nestra_app_perf.py."
                    : "Release observations on this device are eligible for explicit offline export to nestra_app_perf.py.")
                 : (polish
                    ? "Dane z symulatora, kompilacji Debug lub sesji testowej są ściśle oddzielone i nigdy nie zostaną wyeksportowane jako dowód z fizycznego iPhone’a."
                    : "Simulator, Debug, and synthetic QA observations are strictly separated and can never be exported as physical Release iPhone evidence."))
                .font(.footnote)
                .foregroundStyle(NestraTheme.muted)
                .fixedSize(horizontal: false, vertical: true)
                .accessibilityIdentifier("perf-export-separation-notice")
        }
        .nestraCard()
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("perf-export-provenance-card")
    }

    private func provenanceRow(_ label: String, value: String) -> some View {
        HStack {
            Text(label).foregroundStyle(NestraTheme.muted)
            Spacer()
            Text(value).foregroundStyle(NestraTheme.ink)
        }
    }

    private var separationCountsCard: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(polish ? "Zebrane obserwacje (oddzielne bufory)" : "Captured observations (separate buckets)")
                .font(.subheadline.weight(.semibold))

            HStack(spacing: 10) {
                countTile(
                    title: polish ? "Fizyczny Release" : "Physical Release",
                    count: physicalObservations.count,
                    tint: NestraTheme.emerald,
                    identifier: "perf-export-physical-count"
                )
                countTile(
                    title: polish ? "Symulator / Debug" : "Simulator / Debug",
                    count: nonPhysicalObservations.count,
                    tint: NestraTheme.amber,
                    identifier: "perf-export-nonphysical-count"
                )
            }

            let scenarioCounts = groupedScenarioCounts(physicalObservations + nonPhysicalObservations)
            if !scenarioCounts.isEmpty {
                Divider()
                ForEach(scenarioCounts, id: \.scenario) { entry in
                    HStack {
                        Text(HillClimbPresentation.scenarioLabel(entry.scenario, polish: polish))
                            .font(.caption)
                            .foregroundStyle(NestraTheme.ink)
                        Spacer()
                        Text("\(entry.count)")
                            .font(.caption.monospacedDigit().weight(.semibold))
                            .foregroundStyle(NestraTheme.muted)
                    }
                }
            }
        }
        .nestraCard()
    }

    private func countTile(title: String, count: Int, tint: Color, identifier: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
                .font(.caption2.weight(.semibold))
                .foregroundStyle(NestraTheme.muted)
            Text("\(count)")
                .font(.title2.bold().monospacedDigit())
                .foregroundStyle(count > 0 ? tint : NestraTheme.muted)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(NestraTheme.secondarySurface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier(identifier)
    }

    private var exportOptionsCard: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(polish ? "Metadane eksportu (nestra_app_perf.py)" : "Export metadata (nestra_app_perf.py)")
                .font(.subheadline.weight(.semibold))

            VStack(alignment: .leading, spacing: 6) {
                Text(polish ? "Wariant" : "Variant")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(NestraTheme.muted)
                Picker(polish ? "Wariant" : "Variant", selection: $variant) {
                    Text(polish ? "Baza (baseline)" : "Baseline").tag(PerformanceVariant.baseline)
                    Text(polish ? "Kandydat (candidate)" : "Candidate").tag(PerformanceVariant.candidate)
                }
                .pickerStyle(.segmented)
            }

            VStack(alignment: .leading, spacing: 6) {
                Text(polish ? "Kolejność par" : "Pair order")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(NestraTheme.muted)
                Picker(polish ? "Kolejność par" : "Pair order", selection: $order) {
                    Text("AB").tag(PerformancePairOrder.ab)
                    Text("BA").tag(PerformancePairOrder.ba)
                }
                .pickerStyle(.segmented)
            }

            VStack(alignment: .leading, spacing: 6) {
                Text(polish ? "Numer pierwszej pary" : "First pair number")
                    .font(.caption.weight(.semibold))
                TextField("1", text: $firstPair)
                    .keyboardType(.numberPad)
                    .textFieldStyle(.roundedBorder)
                    .accessibilityIdentifier("perf-first-pair")
                Text(polish ? "Wpisz ten sam numer dla obu wersji. Zwiększ go po każdej serii w tej samej kolejności."
                            : "Use the same number for both builds. Advance it after each batch in the same order.")
                    .font(.caption).foregroundStyle(NestraTheme.muted)
            }

            VStack(alignment: .leading, spacing: 6) {
                Text(polish ? "Podział zbioru" : "Dataset split")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(NestraTheme.muted)
                Picker(polish ? "Podział zbioru" : "Dataset split", selection: $datasetSplit) {
                    Text("holdout").tag(PerformanceDatasetSplit.holdout)
                    Text("separate").tag(PerformanceDatasetSplit.separate)
                }
                .pickerStyle(.segmented)
            }

            VStack(alignment: .leading, spacing: 4) {
                Text(polish ? "Identyfikator zbioru (dataset_id)" : "Dataset ID")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(NestraTheme.muted)
                TextField("ios-release-holdout-v1", text: $datasetId)
                    .textFieldStyle(.roundedBorder)
                    .autocorrectionDisabled()
                    .textInputAutocapitalization(.never)
            }

            VStack(alignment: .leading, spacing: 4) {
                Text(polish ? "Profil sieci (wymagany)" : "Network profile (required)")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(NestraTheme.muted)
                TextField("LAN / LTE / offline", text: $networkProfile)
                    .textFieldStyle(.roundedBorder)
                    .autocorrectionDisabled()
            }
        }
        .nestraCard()
    }

    private var exportActionsCard: some View {
        let canExportPhysical = environment.isPhysicalRelease && !physicalObservations.isEmpty
            && (Int(firstPair) ?? 0) > 0 && !networkProfile.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            && !datasetId.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        return VStack(alignment: .leading, spacing: 10) {
            Button {
                runPhysicalExport()
            } label: {
                Label(
                    polish ? "Eksportuj fizyczne pomiary Release (JSONL)" : "Export Physical Release JSONL (Offline)",
                    systemImage: "square.and.arrow.up"
                )
                .frame(maxWidth: .infinity)
            }
            .buttonStyle(NestraPrimaryButtonStyle(tint: NestraTheme.emerald))
            .disabled(!canExportPhysical)
            .accessibilityIdentifier("perf-export-physical-button")

            if !environment.isPhysicalRelease {
                Text(polish
                     ? "Eksport fizyczny jest zablokowany poza kompilacją Release na fizycznym iPhonie."
                     : "Physical Release export is locked outside a Release build on a physical iPhone.")
                    .font(.caption)
                    .foregroundStyle(NestraTheme.amber)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityIdentifier("perf-export-physical-locked-note")
            }

            if !nonPhysicalObservations.isEmpty {
                Button {
                    runNonPhysicalDiagnosticExport()
                } label: {
                    Label(
                        polish ? "Eksportuj log diagnostyczny (niefizyczny)" : "Export Non-Physical Diagnostic JSONL",
                        systemImage: "doc.text"
                    )
                    .frame(maxWidth: .infinity)
                }
                .buttonStyle(NestraSecondaryButtonStyle())
                .accessibilityIdentifier("perf-export-diagnostic-button")
            }

            if !physicalObservations.isEmpty || !nonPhysicalObservations.isEmpty {
                Button(role: .destructive) {
                    monitor.reset()
                    artifact = nil
                    exportError = nil
                    refreshTick += 1
                } label: {
                    Text(polish ? "Wyczyść zebrane obserwacje" : "Clear captured observations")
                        .frame(maxWidth: .infinity, minHeight: 44)
                }
                .accessibilityIdentifier("perf-export-clear-button")
            }
        }
        .nestraCard()
    }

    private func exportedArtifactCard(_ exported: PhysicalPerfExportArtifact) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Label(
                    exported.isPhysicalRelease
                        ? (polish ? "Plik fizyczny Release gotowy" : "Physical Release JSONL ready")
                        : (polish ? "Plik diagnostyczny (niefizyczny) gotowy" : "Non-physical diagnostic JSONL ready"),
                    systemImage: exported.isPhysicalRelease ? "checkmark.seal.fill" : "info.circle.fill"
                )
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(exported.isPhysicalRelease ? NestraTheme.emerald : NestraTheme.amber)
                Spacer()
            }

            Text(exported.fileName)
                .font(.caption.monospaced())
                .textSelection(.enabled)

            Text(polish
                 ? "Wiersze: \(exported.observationCount) · Źródło: \(exported.source.rawValue) · Kompilacja: \(exported.buildConfig.rawValue)"
                 : "Records: \(exported.observationCount) · Source: \(exported.source.rawValue) · Build: \(exported.buildConfig.rawValue)")
                .font(.caption)
                .foregroundStyle(NestraTheme.muted)

            Text(exported.cliValidationCommand)
                .font(.caption2.monospaced())
                .padding(8)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(NestraTheme.secondarySurface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                .textSelection(.enabled)

            ShareLink(item: exported.fileURL) {
                Label(polish ? "Udostępnij plik JSONL (offline)" : "Share JSONL File (Offline)", systemImage: "square.and.arrow.up")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(NestraPrimaryButtonStyle())
            .accessibilityIdentifier("perf-export-share-link")
        }
        .nestraCard()
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("perf-export-artifact-card")
    }

    private func runPhysicalExport() {
        exportError = nil
        do {
            artifact = try AppPerformanceOfflineExporter.exportPhysicalReleaseJSONL(
                observations: physicalObservations,
                environment: environment,
                variant: variant,
                order: order,
                datasetId: datasetId,
                datasetSplit: datasetSplit,
                networkProfile: networkProfile,
                firstPair: Int(firstPair) ?? 0
            )
        } catch {
            artifact = nil
            exportError = error.localizedDescription
        }
    }

    private func runNonPhysicalDiagnosticExport() {
        exportError = nil
        do {
            artifact = try AppPerformanceOfflineExporter.exportNonPhysicalDiagnosticJSONL(
                observations: nonPhysicalObservations,
                environment: environment,
                variant: variant,
                order: order,
                datasetId: datasetId,
                networkProfile: networkProfile
            )
        } catch {
            artifact = nil
            exportError = error.localizedDescription
        }
    }

    private func groupedScenarioCounts(_ items: [RecordedPerformanceObservation]) -> [(scenario: String, count: Int)] {
        var counts: [String: Int] = [:]
        for item in items {
            counts[item.scenario, default: 0] += 1
        }
        return counts.sorted { $0.key < $1.key }.map { (scenario: $0.key, count: $0.value) }
    }
}
