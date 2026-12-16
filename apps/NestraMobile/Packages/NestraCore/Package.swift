// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "NestraCore",
    platforms: [
        .iOS(.v17),
        .macOS(.v14),
    ],
    products: [
        .library(
            name: "NestraCore",
            targets: ["NestraCore"]
        ),
    ],
    targets: [
        .target(
            name: "NestraCore",
            path: "Sources/NestraCore"
        ),
        .testTarget(
            name: "NestraCoreTests",
            dependencies: ["NestraCore"],
            path: "Tests/NestraCoreTests"
        ),
    ]
)
