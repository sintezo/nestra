@preconcurrency import AVFoundation
import NestraCore
import SwiftUI

struct PairingFlowSheet: View {
    @Environment(\.dismiss) private var dismiss
    let coordinator: NestraCoordinator

    @State private var pendingPayload: PairingPayload?
    @State private var manualOrigin = "https://"
    @State private var manualNodeId = ""
    @State private var manualCode = ""
    @State private var manualURI = ""
    @State private var deviceLabel = UIDevice.current.name
    @State private var showCamera = false
    @State private var errorMessage: String?
    @State private var isRedeeming = false

    init(coordinator: NestraCoordinator, initialPayload: PairingPayload? = nil, scanFirst: Bool = false) {
        self.coordinator = coordinator
        _showCamera = State(initialValue: scanFirst && initialPayload == nil)
        _pendingPayload = State(initialValue: initialPayload)
    }

    var body: some View {
        if showCamera {
            QRScannerSheet { scanned in
                guard showCamera else { return }
                showCamera = false
                handleScannedURI(scanned)
            }
        } else {
            NavigationStack {
                Group {
                    if let payload = pendingPayload {
                        confirmationView(payload)
                    } else {
                        entryView
                    }
                }
                .navigationTitle(pendingPayload == nil ? "Pair a Mac" : "Confirm Pairing")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("Cancel") { dismiss() }
                    }
                }
            }
        }
    }

    private var entryView: some View {
        Form {
            Section("Manual Entry") {
                TextField("Mac address", text: $manualOrigin)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .keyboardType(.URL)
                TextField("Mac ID (optional)", text: $manualNodeId)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                SecureField("One-Time Pairing Code", text: $manualCode)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                Button("Review Manual Pairing") {
                    prepareManualPayload()
                }
                .disabled(manualCode.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }

            Section("Pairing link") {
                TextField("Paste a link from your Mac", text: $manualURI)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                Button("Review Link") { handleScannedURI(manualURI) }
                    .disabled(manualURI.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }

            Button { showCamera = true } label: {
                Label("Scan Mac QR", systemImage: "qrcode.viewfinder")
            }

            if let errorMessage {
                Section {
                    Text(errorMessage)
                        .foregroundStyle(NestraTheme.rose)
                        .font(.footnote)
                }
            }
        }
    }

    private func confirmationView(_ payload: PairingPayload) -> some View {
        Form {
            Section("Verify your Mac") {
                LabeledContent("Address", value: payload.origin)
                LabeledContent("Mac ID", value: payload.nodeId.isEmpty ? "Checked when pairing" : payload.nodeId)
                LabeledContent("Access", value: pairingAccess(payload.scopes))
                if !payload.expiresAtRaw.isEmpty {
                    LabeledContent("Expires", value: payload.expiresAtRaw)
                }
            }

            Section("This Device") {
                TextField("Device Label", text: $deviceLabel)
            }

            Section {
                Button {
                    Task { await completePairing(payload) }
                } label: {
                    if isRedeeming {
                        ProgressView()
                            .frame(maxWidth: .infinity)
                    } else {
                        Text("Confirm Pairing")
                            .font(.headline)
                            .frame(maxWidth: .infinity)
                    }
                }
                .disabled(isRedeeming || payload.isExpired)
                .tint(NestraTheme.cyan)

                Button("Back", role: .cancel) {
                    pendingPayload = nil
                    errorMessage = nil
                }
            } footer: {
                Text("Your device saves access in Keychain and discards the pairing code.")
            }

            if let errorMessage {
                Section {
                    Text(errorMessage)
                        .foregroundStyle(NestraTheme.rose)
                        .font(.footnote)
                }
            }
        }
    }

    private func handleScannedURI(_ raw: String) {
        errorMessage = nil
        do {
            pendingPayload = try PairingURIParser.parse(raw)
            NestraHaptics.success()
        } catch {
            errorMessage = mobileMessage(error)
        }
    }

    private func prepareManualPayload() {
        errorMessage = nil
        do {
            let norm = try OriginGuard.normalize(manualOrigin)
            let code = manualCode.trimmingCharacters(in: .whitespacesAndNewlines)
            guard code.count >= 6 else {
                errorMessage = "Pairing code must be at least 6 characters."
                return
            }
            pendingPayload = PairingPayload(
                version: 1,
                origin: norm,
                nodeId: manualNodeId.trimmingCharacters(in: .whitespacesAndNewlines),
                code: code,
                scopes: ["read"],
                expiresAt: nil,
                expiresAtRaw: "",
                label: deviceLabel
            )
        } catch {
            errorMessage = mobileMessage(error)
        }
    }

    private func completePairing(_ payload: PairingPayload) async {
        isRedeeming = true
        errorMessage = nil
        defer { isRedeeming = false }
        do {
            _ = try await coordinator.confirmAndCompletePairing(payload: payload, deviceLabel: deviceLabel)
            dismiss()
        } catch {
            errorMessage = mobileMessage(error)
        }
    }
}

struct QRScannerSheet: View {
    @Environment(\.dismiss) private var dismiss
    let onScan: (String) -> Void
    @State private var cameraError: String?

    var body: some View {
        NavigationStack {
            ZStack {
                if let cameraError {
                    ContentUnavailableView("Camera Unavailable", systemImage: "camera.fill", description: Text(cameraError))
                } else {
                    AVQRScannerView(onScan: onScan, onError: { cameraError = $0 })
                        .ignoresSafeArea()
                    VStack {
                        Spacer()
                        Text("Point at Nestra pairing QR code")
                            .font(.subheadline.weight(.medium))
                            .padding(.horizontal, 16)
                            .padding(.vertical, 10)
                            .background(.ultraThinMaterial, in: Capsule())
                            .padding(.bottom, 32)
                    }
                }
            }
            .navigationTitle("Scan QR")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Close") { dismiss() }
                }
            }
        }
    }
}

private struct AVQRScannerView: UIViewControllerRepresentable {
    let onScan: (String) -> Void
    let onError: (String) -> Void

    func makeUIViewController(context: Context) -> QRScannerController {
        let vc = QRScannerController()
        vc.onScan = onScan
        vc.onError = onError
        return vc
    }

    func updateUIViewController(_ uiViewController: QRScannerController, context: Context) {}
}

private final class QRScannerController: UIViewController, @preconcurrency AVCaptureMetadataOutputObjectsDelegate {
    var onScan: ((String) -> Void)?
    var onError: ((String) -> Void)?
    private let session = AVCaptureSession()
    private let sessionQueue = DispatchQueue(label: "dev.nestra.mobile.qr.session")
    private var previewLayer: AVCaptureVideoPreviewLayer?
    private var didDeliver = false

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .black
        guard let device = AVCaptureDevice.default(for: .video),
              let input = try? AVCaptureDeviceInput(device: device),
              session.canAddInput(input) else {
            onError?("Camera access is unavailable on this device or simulator.")
            return
        }
        session.addInput(input)

        let output = AVCaptureMetadataOutput()
        guard session.canAddOutput(output) else {
            onError?("Unable to initialize QR metadata scanner.")
            return
        }
        session.addOutput(output)
        output.setMetadataObjectsDelegate(self, queue: .main)
        output.metadataObjectTypes = [.qr]

        let layer = AVCaptureVideoPreviewLayer(session: session)
        layer.videoGravity = .resizeAspectFill
        layer.frame = view.bounds
        view.layer.addSublayer(layer)
        previewLayer = layer

        nonisolated(unsafe) let captureSession = session
        sessionQueue.async {
            captureSession.startRunning()
        }
    }

    override func viewDidLayoutSubviews() {
        super.viewDidLayoutSubviews()
        previewLayer?.frame = view.bounds
    }

    override func viewWillDisappear(_ animated: Bool) {
        super.viewWillDisappear(animated)
        nonisolated(unsafe) let captureSession = session
        sessionQueue.async {
            if captureSession.isRunning {
                captureSession.stopRunning()
            }
        }
    }

    func metadataOutput(
        _ output: AVCaptureMetadataOutput,
        didOutput metadataObjects: [AVMetadataObject],
        from connection: AVCaptureConnection
    ) {
        guard !didDeliver,
              let obj = metadataObjects.first as? AVMetadataMachineReadableCodeObject,
              let value = obj.stringValue,
              !value.isEmpty else {
            return
        }
        didDeliver = true
        nonisolated(unsafe) let captureSession = session
        sessionQueue.async {
            captureSession.stopRunning()
        }
        onScan?(value)
    }
}
