import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    // The Flutter Gradle Plugin must be applied after the Android and Kotlin Gradle plugins.
    id("dev.flutter.flutter-gradle-plugin")
}

dependencies {
    implementation("androidx.work:work-runtime-ktx:2.9.0")
}

// Release signing material never lives in this repository. It is read from
// android/key.properties (git-ignored) or from the environment, which is what a
// CI job with encrypted secrets uses.
val keystoreProperties = Properties().apply {
    val file = rootProject.file("key.properties")
    if (file.exists()) {
        file.inputStream().use { load(it) }
    }
}

fun signingValue(propertyKey: String, envKey: String): String? =
    keystoreProperties.getProperty(propertyKey)?.takeIf { it.isNotBlank() }
        ?: System.getenv(envKey)?.takeIf { it.isNotBlank() }

val releaseStoreFile = signingValue("storeFile", "VIDORA_KEYSTORE_PATH")
val releaseStorePassword = signingValue("storePassword", "VIDORA_KEYSTORE_PASSWORD")
val releaseKeyAlias = signingValue("keyAlias", "VIDORA_KEY_ALIAS")
val releaseKeyPassword = signingValue("keyPassword", "VIDORA_KEY_PASSWORD")
val hasReleaseSigning = listOf(
    releaseStoreFile,
    releaseStorePassword,
    releaseKeyAlias,
    releaseKeyPassword,
).all { it != null }

if (!hasReleaseSigning) {
    logger.warn(
        "Vidora: no release keystore configured (android/key.properties or " +
            "VIDORA_KEYSTORE_PATH/VIDORA_KEYSTORE_PASSWORD/VIDORA_KEY_ALIAS/" +
            "VIDORA_KEY_PASSWORD). The release build falls back to the debug key " +
            "and must not be published.",
    )
}

android {
    namespace = "com.vidora.vidora"
    // flutter_secure_storage requires its consumers to compile against API 37.
    compileSdk = 37
    ndkVersion = flutter.ndkVersion

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    defaultConfig {
        // Stable application ID for the Vidora Android application.
        applicationId = "com.vidora.vidora"
        // You can update the following values to match your application needs.
        // For more information, see: https://flutter.dev/to/review-gradle-config.
        minSdk = flutter.minSdkVersion
        targetSdk = flutter.targetSdkVersion
        // Uses the version code from pubspec.yaml. When using split APKs, 1000 * ABI_VERSION
        // is added automatically by Flutter. (https://developer.android.com/studio/build/configure-apk-splits#configure-APK-versions)
        // You can force using the value of versionCode by specifying the `-P force-version-code-ignoring-abi=true`
        // flag during build.
        versionCode = flutter.versionCode
        versionName = flutter.versionName
    }

    signingConfigs {
        if (hasReleaseSigning) {
            create("release") {
                storeFile = file(releaseStoreFile!!)
                storePassword = releaseStorePassword
                keyAlias = releaseKeyAlias
                keyPassword = releaseKeyPassword
            }
        }
    }

    buildTypes {
        release {
            // A real keystore produces a publishable APK. Without one the build
            // still works (and CI keeps validating it) but is debug-signed, so it
            // cannot be uploaded anywhere as a release artifact.
            signingConfig = if (hasReleaseSigning) {
                signingConfigs.getByName("release")
            } else {
                signingConfigs.getByName("debug")
            }
        }
    }
}

kotlin {
    compilerOptions {
        jvmTarget = org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17
    }
}

flutter {
    source = "../.."
}
