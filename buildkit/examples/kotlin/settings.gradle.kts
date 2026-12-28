// Three small apps with code in Kotlin, each in the way that Kotlin has for it:
//   App          a SwiftUI app that calls the module shared
//   ComposeApp   an app whose screen is Compose, in the module compose
//   PodApp       a SwiftUI app that has the module counted as a pod
pluginManagement {
    repositories {
        gradlePluginPortal()
        mavenCentral()
        google()
    }
}
dependencyResolutionManagement {
    repositories {
        mavenCentral()
        google()
    }
}
rootProject.name = "Tally"
include(":shared", ":compose", ":counted")
