import SwiftUI
import AVFoundation

/// Camera QR scanner. The on-screen code encodes the relay host AND the pairing
/// code, so a single scan replaces both discovery and typing.
struct ScannerView: UIViewControllerRepresentable {
    var onFound: (String) -> Void
    var onError: (String) -> Void

    func makeUIViewController(context: Context) -> ScannerVC {
        let vc = ScannerVC()
        vc.onFound = onFound
        vc.onError = onError
        return vc
    }
    func updateUIViewController(_ vc: ScannerVC, context: Context) {}
}

final class ScannerVC: UIViewController, AVCaptureMetadataOutputObjectsDelegate {
    var onFound: ((String) -> Void)?
    var onError: ((String) -> Void)?

    private let session = AVCaptureSession()
    private var preview: AVCaptureVideoPreviewLayer?
    private var handled = false
    private let box = UIView()

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .black
        requestAccessThenStart()
    }

    /// Ask for camera access explicitly. Without this the session can start with
    /// no input and just render a black rectangle — which looks like a bug.
    private func requestAccessThenStart() {
        switch AVCaptureDevice.authorizationStatus(for: .video) {
        case .authorized:
            configure()
        case .notDetermined:
            AVCaptureDevice.requestAccess(for: .video) { [weak self] ok in
                DispatchQueue.main.async {
                    ok ? self?.configure()
                       : self?.onError?("Camera access was denied.")
                }
            }
        case .denied, .restricted:
            onError?("Camera access is off. Enable it in Settings → iMicobo.")
        @unknown default:
            onError?("Camera unavailable.")
        }
    }

    private func configure() {
        guard let device = AVCaptureDevice.default(for: .video) else {
            onError?("No camera on this device."); return
        }
        guard let input = try? AVCaptureDeviceInput(device: device),
              session.canAddInput(input) else {
            onError?("Couldn't open the camera."); return
        }

        session.beginConfiguration()
        session.addInput(input)

        let output = AVCaptureMetadataOutput()
        guard session.canAddOutput(output) else {
            session.commitConfiguration()
            onError?("Couldn't start QR detection."); return
        }
        session.addOutput(output)
        output.setMetadataObjectsDelegate(self, queue: .main)
        output.metadataObjectTypes = [.qr]
        session.commitConfiguration()

        let layer = AVCaptureVideoPreviewLayer(session: session)
        layer.videoGravity = .resizeAspectFill
        layer.frame = view.bounds
        view.layer.insertSublayer(layer, at: 0)
        preview = layer

        box.layer.borderColor = UIColor.systemMint.cgColor
        box.layer.borderWidth = 3
        box.layer.cornerRadius = 16
        box.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(box)
        NSLayoutConstraint.activate([
            box.centerXAnchor.constraint(equalTo: view.centerXAnchor),
            box.centerYAnchor.constraint(equalTo: view.centerYAnchor),
            box.widthAnchor.constraint(equalTo: view.widthAnchor, multiplier: 0.7),
            box.heightAnchor.constraint(equalTo: box.widthAnchor),
        ])

        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            self?.session.startRunning()
        }
    }

    override func viewDidLayoutSubviews() {
        super.viewDidLayoutSubviews()
        preview?.frame = view.bounds      // the SwiftUI frame isn't known in viewDidLoad
    }

    override func viewWillDisappear(_ animated: Bool) {
        super.viewWillDisappear(animated)
        if session.isRunning { session.stopRunning() }
    }

    func metadataOutput(_ output: AVCaptureMetadataOutput,
                        didOutput objects: [AVMetadataObject],
                        from connection: AVCaptureConnection) {
        guard !handled,
              let obj = objects.first as? AVMetadataMachineReadableCodeObject,
              let s = obj.stringValue else { return }
        handled = true
        UINotificationFeedbackGenerator().notificationOccurred(.success)
        session.stopRunning()
        onFound?(s)
    }
}
