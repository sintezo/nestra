import CryptoKit
import Foundation

let args = CommandLine.arguments
guard args.count == 4, let rawKey = Data(base64Encoded: args[1]),
      let key = try? Curve25519.Signing.PublicKey(rawRepresentation: rawKey),
      let signature = Data(base64Encoded: args[2]),
      let message = try? Data(contentsOf: URL(fileURLWithPath: args[3])),
      key.isValidSignature(signature, for: message) else {
    FileHandle.standardError.write(Data("Sparkle signing key mismatch\n".utf8))
    exit(1)
}
