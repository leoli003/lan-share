plugins {
    id("com.android.application")
}

android {
    namespace = "com.lanshare.app"
    compileSdk = 37
    compileSdkMinor = 0

    defaultConfig {
        applicationId = "com.lanshare.app"
        minSdk = 24
        targetSdk = 35
        versionCode = 1
        versionName = "1.0"
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            // Personal-use build: sign the release APK with the local debug key so it
            // installs without a separate keystore. Replace with a real keystore if you
            // ever publish this.
            signingConfig = signingConfigs.getByName("debug")
        }
    }
}
