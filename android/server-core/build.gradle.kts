import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    id("org.jetbrains.kotlin.jvm")
    application
}

// Pure JVM: the protocol server the Android app runs, kept free of Android
// imports so the routes can be tested on the JVM (and the desktop app can
// be pointed at `:server-core:run` instead of a device).
java {
    sourceCompatibility = JavaVersion.VERSION_17
    targetCompatibility = JavaVersion.VERSION_17
}

kotlin {
    compilerOptions {
        jvmTarget.set(JvmTarget.JVM_17)
    }
}

dependencies {
    implementation("io.ktor:ktor-server-core:3.6.3")
    implementation("io.ktor:ktor-server-cio:3.6.3")
    // Ktor logs through SLF4J; nop keeps logcat clean on the phone.
    implementation("org.slf4j:slf4j-nop:2.0.17")
    // JVM copy of org.json. The Android app excludes this and uses the
    // platform's own org.json instead (see app/build.gradle.kts).
    implementation("org.json:json:20261213")

    testImplementation("junit:junit:4.13.2")
}

application {
    mainClass.set("org.acreetionos.phone.server.DevServerKt")
}
