plugins {
    id("com.android.application")
}

val releaseStore = System.getenv("WMCP_KEYSTORE_FILE")

android {
    namespace = "com.gusansoft.whatsappmcp"
    compileSdk = 36

    defaultConfig {
        applicationId = "com.gusansoft.whatsappmcp"
        minSdk = 26
        targetSdk = 36
        versionCode = (System.getenv("WMCP_VERSION_CODE") ?: "1").toInt()
        versionName = "0.1." + (System.getenv("WMCP_VERSION_CODE") ?: "0")
    }

    signingConfigs {
        if (releaseStore != null) {
            create("release") {
                storeFile = file(releaseStore)
                storePassword = System.getenv("WMCP_KEYSTORE_PASSWORD")
                keyAlias = System.getenv("WMCP_KEY_ALIAS") ?: "wmcp"
                keyPassword = System.getenv("WMCP_KEY_PASSWORD") ?: System.getenv("WMCP_KEYSTORE_PASSWORD")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            if (releaseStore != null) {
                signingConfig = signingConfigs.getByName("release")
            }
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    buildFeatures {
        buildConfig = true
    }

    lint {
        abortOnError = false
    }
}

dependencies {
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    // Escáner de QR de Google Play services: no necesita permiso de cámara (lo gestiona el sistema).
    implementation("com.google.android.gms:play-services-code-scanner:16.1.0")
}
