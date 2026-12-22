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
        // Overridable at build time: ./gradlew assembleRelease -PverCode=4 -PverName=1.3
        versionCode = (project.findProperty("verCode") as String?)?.toIntOrNull() ?: 4
        versionName = (project.findProperty("verName") as String?) ?: "1.3"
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
