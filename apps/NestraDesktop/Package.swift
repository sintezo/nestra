// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "NestraDesktop",
    platforms: [.macOS(.v14)],
    dependencies: [.package(path: "../NestraMobile/Packages/NestraCore")],
    targets: [
        .executableTarget(name: "NestraDesktop", dependencies: ["NestraCore"]),
        .testTarget(name: "NestraDesktopTests", dependencies: ["NestraDesktop", "NestraCore"])
    ]
)
