plugins {
    kotlin("multiplatform")
    kotlin("native.cocoapods")
}

version = "1.0"

kotlin {
    iosArm64()
    iosSimulatorArm64()

    cocoapods {
        summary = "Counts words, in Kotlin"
        homepage = "https://example.com/tally"
        ios.deploymentTarget = "17.0"
        podfile = project.file("../PodApp/Podfile")
        framework {
            baseName = "Counted"
            isStatic = true
        }
    }
}
