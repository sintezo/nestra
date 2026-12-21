@preconcurrency import AVFoundation
import NestraCore
import SwiftUI

struct PairingFlowSheet: View {
    @Environment(\.dismiss) private var dismiss
    let coordinator: NestraCoordinator

    @State private var pendingPayload: PairingPayload?
    @State private var isManualCode = false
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
            QRScannerSheet(onManual: { showCamera = false }) { scanned in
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
                        Button("Cancel") { dismiss() }.disabled(isRedeeming)
                    }
                }
            }
            .tint(NestraTheme.neon)
            .interactiveDismissDisabled(isRedeeming)
        }
    }

    private var entryView: some View {
        Form {
            if let errorMessage {
                Text(errorMessage).font(.footnote).foregroundStyle(NestraTheme.rose)
            }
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
        }
        .scrollDismissesKeyboard(.interactively)
        .scrollContentBackground(.hidden)
        .background(NestraTheme.canvas.ignoresSafeArea())
    }

    private func confirmationView(_ payload: PairingPayload) -> some View {
        let knownMac = coordinator.nodes.first { $0.id == payload.nodeId && $0.origin == payload.origin }
        return ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                HStack(spacing: 14) {
                    NestraBrandMark().frame(width: 56, height: 56).accessibilityHidden(true)
                    VStack(alignment: .leading, spacing: 4) {
                        Text("Verify your Mac").font(NestraTheme.Typography.title)
                        Text("Check the domain and access before pairing.")
                            .font(.subheadline).foregroundStyle(NestraTheme.muted)
                    }
                }
                VStack(alignment: .leading, spacing: 12) {
                    Label("Mac", systemImage: "desktopcomputer")
                        .font(NestraTheme.Typography.label).foregroundStyle(NestraTheme.muted)
                    Text(knownMac?.displayName ?? friendlyHost(payload.origin))
                        .font(.headline).fixedSize(horizontal: false, vertical: true)
                    if let expiry = payload.expiresAt {
                        TimelineView(.periodic(from: .now, by: 1)) { context in
                            let remaining = max(0, Int(ceil(expiry.timeIntervalSince(context.date))))
                            let time = Duration.seconds(remaining).formatted(.time(pattern: .minuteSecond))
                            Label(remaining == 0 ? "Expired · Get a new code on your Mac" : "Expires in \(time)",
                                  systemImage: "timer")
                                .monospacedDigit().font(.subheadline.weight(.semibold))
                                .foregroundStyle(remaining == 0 ? NestraTheme.rose : NestraTheme.amber)
                        }
                    } else {
                        Label("Your Mac checks expiration when pairing.", systemImage: "timer")
                            .font(.footnote).foregroundStyle(NestraTheme.muted)
                    }
                    Divider()
                    DisclosureGroup("Connection details") {
                        VStack(alignment: .leading, spacing: 6) {
                            Text(verbatim: payload.origin)
                            Text(verbatim: payload.nodeId.isEmpty ? "Host ID verified when pairing" : payload.nodeId)
                        }
                        .font(NestraTheme.Typography.code)
                        .foregroundStyle(NestraTheme.muted)
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.top, 6)
                    }
                    .font(.footnote.weight(.medium))
                }
                .nestraCard()
                VStack(alignment: .leading, spacing: 10) {
                    Text("Access on this device").font(.headline)
                    if isManualCode {
                        Text("Check the permissions for this code on your Mac.").font(.footnote)
                    } else {
                        ForEach(["read", "code_read", "chat", "decide", "admin"].filter(payload.scopes.contains), id: \.self) { scope in
                            capability(scope)
                        }
                    }
                    Divider()
                    TextField("Device label", text: $deviceLabel)
                        .accessibilityLabel("Device label")
                        .padding(12)
                        .background(NestraTheme.secondarySurface, in: RoundedRectangle(cornerRadius: 12))
                        .disabled(isRedeeming)
                }
                .nestraCard()
                if let errorMessage {
                    Text(errorMessage).foregroundStyle(NestraTheme.rose).font(.footnote)
                }
                TimelineView(.periodic(from: .now, by: 1)) { _ in
                    Button { Task { await completePairing(payload) } } label: {
                        if isRedeeming {
                            ProgressView().frame(maxWidth: .infinity)
                        } else {
                            Label("Confirm pairing", systemImage: "lock.shield")
                                .frame(maxWidth: .infinity)
                        }
                    }
                    .buttonStyle(NestraPrimaryButtonStyle())
                    .disabled(isRedeeming || payload.isExpired)
                }
                Text("Access stays in Keychain. The one-time code is discarded.")
                    .font(.footnote).foregroundStyle(NestraTheme.muted)
                Button("Use a different code") {
                    pendingPayload = nil
                    manualCode = ""
                    errorMessage = nil
                }
                .frame(maxWidth: .infinity, minHeight: 44)
                .disabled(isRedeeming)
            }
            .padding(18).frame(maxWidth: 560)
        }
        .scrollDismissesKeyboard(.interactively)
        .background(NestraTheme.canvas.ignoresSafeArea())
    }

    private func friendlyHost(_ origin: String) -> String {
        guard let comps = URLComponents(string: origin), let host = comps.host, !host.isEmpty else {
            return origin
        }
        if host == "127.0.0.1" || host == "localhost" {
            return "Local Mac"
        }
        return host
    }

    private func capability(_ scope: String) -> some View {
        let item: (String, String, Color) = switch scope {
        case "read": ("View progress", "eye", NestraTheme.emerald)
        case "code_read": ("Inspect project code (read-only)", "doc.text.magnifyingglass", NestraTheme.emerald)
        case "chat": ("Consult & plan", "bubble.left.and.bubble.right", NestraTheme.cyan)
        case "decide": ("Approve decisions", "checkmark.seal", NestraTheme.amber)
        default: ("Manage Mac access", "key", NestraTheme.rose)
        }
        return Label(item.0, systemImage: item.1)
            .font(.subheadline.weight(.semibold))
            .foregroundStyle(item.2)
            .padding(.horizontal, 12).padding(.vertical, 7)
            .background(item.2.opacity(0.10), in: Capsule())
    }

    private func handleScannedURI(_ raw: String) {
        errorMessage = nil
        do {
            pendingPayload = try PairingURIParser.parse(raw)
            isManualCode = false
            manualURI = ""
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
            guard (6...128).contains(code.count) else {
                errorMessage = "Enter the full pairing code from your Mac (6 to 128 characters)."
                return
            }
            isManualCode = true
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
        guard !isRedeeming, !payload.isExpired else { return }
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
    @Environment(\.scenePhase) private var phase
    let onManual: () -> Void
    let onScan: (String) -> Void
    @State private var cameraError: String?
    @State private var authorized = false

    var body: some View {
        let cameraLive = authorized && cameraError == nil
        ZStack {
            if cameraLive {
                Color.black.ignoresSafeArea()
                AVQRScannerView(onScan: onScan, onError: { cameraError = $0 })
                    .ignoresSafeArea()
                ScannerReticle().ignoresSafeArea().allowsHitTesting(false)
            } else {
                NestraTheme.canvas.ignoresSafeArea()
                if let cameraError {
                    ContentUnavailableView("Camera unavailable", systemImage: "camera.fill",
                                           description: Text(cameraError))
                } else {
                    ProgressView()
                }
            }
            VStack {
                HStack {
                    Button { dismiss() } label: {
                        Image(systemName: "xmark").font(.headline)
                            .frame(width: 44, height: 44)
                            .background(cameraLive ? AnyShapeStyle(.black.opacity(0.65)) : AnyShapeStyle(NestraTheme.secondarySurface), in: Circle())
                    }
                    .accessibilityLabel("Close scanner")
                    Spacer()
                    Label("Pair a Mac", systemImage: "qrcode.viewfinder")
                        .font(.headline).padding(.horizontal, 16).frame(minHeight: 44)
                        .background(cameraLive ? AnyShapeStyle(.black.opacity(0.65)) : AnyShapeStyle(NestraTheme.secondarySurface), in: Capsule())
                }
                Spacer()
                if cameraLive {
                    Text("Center the QR code from your Mac in the frame.")
                        .font(.headline).multilineTextAlignment(.center)
                        .padding(16).background(.black.opacity(0.72), in: RoundedRectangle(cornerRadius: 18))
                }
                Button("Enter code manually", action: onManual)
                    .font(.subheadline.bold()).frame(minHeight: 48)
                    .padding(.horizontal, 18)
                    .background(cameraLive ? AnyShapeStyle(.black.opacity(0.72)) : AnyShapeStyle(NestraTheme.secondarySurface), in: Capsule())
            }
            .padding(.horizontal, 22).padding(.vertical, 12)
        }
        .foregroundStyle(cameraLive ? Color.white : NestraTheme.ink)
        .tint(cameraLive ? Color.white : NestraTheme.cyan)
        .task(id: phase) {
            guard phase == .active else { return }
            guard AVCaptureDevice.default(for: .video) != nil else {
                cameraError = "This device has no camera. Enter your code manually."
                return
            }
            let granted = await AVCaptureDevice.requestAccess(for: .video)
            guard !Task.isCancelled else { return }
            authorized = granted
            cameraError = granted ? nil : "Allow camera access in Settings or enter your code manually."
        }
    }
}

private struct ScannerReticle: View {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    static func window(in bounds: CGRect) -> CGRect {
        let side = min(360, bounds.width * 0.74, bounds.height * 0.50)
        return CGRect(x: bounds.midX - side / 2, y: bounds.midY - side / 2, width: side, height: side)
    }

    var body: some View {
        GeometryReader { proxy in
            let bounds = CGRect(origin: .zero, size: proxy.size)
            let window = Self.window(in: bounds)
            Path { mask in
                mask.addRect(bounds)
                mask.addRoundedRect(in: window, cornerSize: CGSize(width: 28, height: 28))
            }
            .fill(RadialGradient(colors: [.black.opacity(0.38), .black.opacity(0.88)],
                                 center: .center, startRadius: window.width / 2, endRadius: bounds.height / 2),
                  style: FillStyle(eoFill: true))
            ZStack {
                ForEach(0..<4) { corner in
                    Path { path in
                        path.move(to: CGPoint(x: 0, y: 58))
                        path.addArc(center: CGPoint(x: 28, y: 28), radius: 28,
                                    startAngle: .degrees(180), endAngle: .degrees(270), clockwise: false)
                        path.addLine(to: CGPoint(x: 58, y: 0))
                    }
                    .stroke(NestraTheme.cyan, style: StrokeStyle(lineWidth: 5, lineCap: .round))
                    .rotationEffect(.degrees(Double(corner) * 90))
                }
            }
            .frame(width: window.width, height: window.height)
            .shadow(color: NestraTheme.cyan.opacity(0.6), radius: 9)
            .phaseAnimator(reduceMotion ? [true] : [true, false]) { view, bright in
                view.opacity(bright ? 1 : 0.65)
            } animation: { _ in .easeInOut(duration: 1.15) }
            .position(x: window.midX, y: window.midY)
        }
        .accessibilityHidden(true)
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
    private var metadataOutput: AVCaptureMetadataOutput?

    private func reportFailure() {
        Task { @MainActor [weak self] in
            self?.onError?("Couldn’t start the camera. Enter your code manually.")
        }
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .black
        guard let device = AVCaptureDevice.default(for: .video),
              let input = try? AVCaptureDeviceInput(device: device),
              session.canAddInput(input) else {
            reportFailure()
            return
        }
        session.addInput(input)

        let output = AVCaptureMetadataOutput()
        guard session.canAddOutput(output) else {
            reportFailure()
            return
        }
        session.addOutput(output)
        metadataOutput = output
        output.setMetadataObjectsDelegate(self, queue: .main)
        output.metadataObjectTypes = [.qr]

        let layer = AVCaptureVideoPreviewLayer(session: session)
        layer.videoGravity = .resizeAspectFill
        layer.frame = view.bounds
        view.layer.addSublayer(layer)
        previewLayer = layer
    }

    override func viewWillAppear(_ animated: Bool) {
        super.viewWillAppear(animated)
        guard previewLayer != nil, !didDeliver else { return }
        NotificationCenter.default.addObserver(
            self, selector: #selector(sessionDidStart(_:)),
            name: AVCaptureSession.didStartRunningNotification, object: session
        )
        nonisolated(unsafe) let captureSession = session
        sessionQueue.async {
            captureSession.startRunning()
        }
    }

    @objc nonisolated private func sessionDidStart(_ notification: Notification) {
        // AVFoundation can post on the session queue. Preview geometry belongs to UIKit.
        Task { @MainActor [weak self] in self?.updateScanRegion() }
    }

    override func viewDidLayoutSubviews() {
        super.viewDidLayoutSubviews()
        previewLayer?.frame = view.bounds
        updateScanRegion()
    }

    private func updateScanRegion() {
        // Keep the default full-frame region until video dimensions are available.
        guard session.isRunning, !didDeliver, let previewLayer, !view.bounds.isEmpty else { return }
        let region = previewLayer.metadataOutputRectConverted(
            fromLayerRect: ScannerReticle.window(in: view.bounds)
        ).intersection(CGRect(x: 0, y: 0, width: 1, height: 1))
        guard !region.isEmpty, region.width > 0, region.height > 0 else { return }
        metadataOutput?.rectOfInterest = region
    }

    override func viewWillDisappear(_ animated: Bool) {
        super.viewWillDisappear(animated)
        NotificationCenter.default.removeObserver(
            self, name: AVCaptureSession.didStartRunningNotification, object: session
        )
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
