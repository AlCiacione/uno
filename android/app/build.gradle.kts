import java.util.Properties

plugins {
    id("com.android.application")
}

// Indirizzo del PC e token del server: da android/uno.properties (non versionato),
// cosi' l'app installata funziona subito senza digitare nulla sul telefono.
val uno = Properties().apply {
    rootProject.file("uno.properties").takeIf { it.exists() }?.inputStream()?.use { load(it) }
}

android {
    namespace = "it.ciacio.uno"
    compileSdk = 36

    defaultConfig {
        applicationId = "it.ciacio.uno"
        minSdk = 30
        targetSdk = 36
        versionCode = 7  // 6 era la 1.4.1, ritirata: senza salire Android rifiuta il downgrade
        versionName = "1.4"
        buildConfigField("String", "UNO_URL", "\"${uno.getProperty("uno.url", "http://192.168.1.2:8765")}\"")
        buildConfigField("String", "UNO_TOKEN", "\"${uno.getProperty("uno.token", "")}\"")
    }

    buildFeatures {
        buildConfig = true
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}
