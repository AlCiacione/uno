package it.ciacio.uno;

import android.content.Context;
import android.content.SharedPreferences;
import android.media.MediaRecorder;

/** Indirizzo del PC e token del server: predefiniti da uno.properties, modificabili dall'app. */
final class Impostazioni {
    private Impostazioni() {}

    private static SharedPreferences prefs(Context ctx) {
        return ctx.getSharedPreferences("uno", Context.MODE_PRIVATE);
    }

    static String url(Context ctx) {
        return prefs(ctx).getString("url", BuildConfig.UNO_URL);
    }

    static String token(Context ctx) {
        return prefs(ctx).getString("token", BuildConfig.UNO_TOKEN);
    }

    static void salva(Context ctx, String url, String token) {
        prefs(ctx).edit().putString("url", url.trim().replaceAll("/+$", "")).putString("token", token.trim()).apply();
    }

    /** Sorgente audio di AudioRecord. Predefinita MIC: su Realme VOICE_RECOGNITION
     *  arrivava ovattata (oltre 1 kHz -44 dB, misurato il 27/10/2026) e Whisper sbagliava. */
    static int sorgente(Context ctx) {
        return prefs(ctx).getInt("sorgente", MediaRecorder.AudioSource.MIC);
    }

    static void salvaSorgente(Context ctx, int sorgente) {
        prefs(ctx).edit().putInt("sorgente", sorgente).apply();
    }

    /** Chat scritta: Uno risponde anche a voce (cuffie) o solo a testo. */
    static boolean voceInChat(Context ctx) {
        return prefs(ctx).getBoolean("voce_chat", false);
    }

    static void salvaVoceInChat(Context ctx, boolean voce) {
        prefs(ctx).edit().putBoolean("voce_chat", voce).apply();
    }
}
