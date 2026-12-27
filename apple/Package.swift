// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "SecondBotApple",
    platforms: [
        .macOS(.v14),
        .iOS(.v17),
    ],
    products: [
        .library(
            name: "SecondBotCore",
            targets: ["SecondBotCore"]
        ),
        .executable(
            name: "SecondBotApp",
            targets: ["SecondBotApp"]
        ),
    ],
    targets: [
        .target(
            name: "SecondBotCore",
            path: "Sources/SecondBotCore"
        ),
        .executableTarget(
            name: "SecondBotApp",
            dependencies: ["SecondBotCore"],
            path: "Sources/SecondBotApp"
        ),
        .testTarget(
            name: "SecondBotCoreTests",
            dependencies: ["SecondBotCore"],
            path: "Tests/SecondBotCoreTests"
        ),
    ]
)
