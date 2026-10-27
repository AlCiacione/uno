package it.ciacio.uno;

import android.app.Activity;
import android.graphics.Color;
import android.media.MediaRecorder;
import android.os.Bundle;
import android.text.InputType;
import android.util.TypedValue;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.RadioButton;
import android.widget.RadioGroup;
import android.widget.TextView;

import java.net.HttpURLConnection;
import java.net.URL;

/** Impostazioni: indirizzo del PC e token, con una prova di collegamento. */
public class MainActivity extends Activity {

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        // Microfono (indispensabile al widget) e notifiche (facoltative: mostrano
        // cosa sta dicendo Uno). Il widget non puo' chiederli da solo.
        requestPermissions(new String[]{android.Manifest.permission.RECORD_AUDIO,
                android.Manifest.permission.POST_NOTIFICATIONS}, 0);
        int pad = dp(16);
        LinearLayout col = new LinearLayout(this);
        col.setOrientation(LinearLayout.VERTICAL);
        col.setPadding(pad, pad * 2, pad, pad);
        col.setBackgroundColor(Color.parseColor("#0B0F14"));

        col.addView(testo("UNO", 28));
        col.addView(testo("Aggiungi il widget dalla home: tieni premuto su uno spazio vuoto, "
                + "Widget, UNO. Un tocco ascolta, un altro tocco lo interrompe. "
                + "Per scrivere invece di parlare: tieni premuta l'icona di UNO, Scrivi.", 15));

        col.addView(testo("Indirizzo del PC", 13));
        EditText url = campo(Impostazioni.url(this), InputType.TYPE_TEXT_VARIATION_URI);
        col.addView(url);
        col.addView(testo("Token", 13));
        EditText token = campo(Impostazioni.token(this),
                InputType.TYPE_TEXT_VARIATION_PASSWORD);
        col.addView(token);

        // Sorgente del microfono: la qualita' cambia molto da telefono a telefono.
        col.addView(testo("Microfono", 13));
        int[] sorgenti = {MediaRecorder.AudioSource.MIC, MediaRecorder.AudioSource.VOICE_RECOGNITION,
                MediaRecorder.AudioSource.VOICE_COMMUNICATION};
        String[] nomi = {"Microfono (consigliato)", "Riconoscimento vocale", "Chiamata (riduce il rumore)"};
        RadioGroup scelta = new RadioGroup(this);
        for (int i = 0; i < sorgenti.length; i++) {
            RadioButton r = new RadioButton(this);
            r.setId(sorgenti[i] + 1000);  // id univoco e non zero
            r.setText(nomi[i]);
            r.setTextColor(Color.parseColor("#E6EDF3"));
            scelta.addView(r);
        }
        scelta.check(Impostazioni.sorgente(this) + 1000);
        scelta.setOnCheckedChangeListener((g, id) -> Impostazioni.salvaSorgente(this, id - 1000));
        col.addView(scelta);

        TextView esito = testo("", 15);
        Button prova = new Button(this);
        prova.setText("Salva e prova");
        prova.setOnClickListener(v -> {
            Impostazioni.salva(this, url.getText().toString(), token.getText().toString());
            esito.setText("Provo…");
            new Thread(() -> {
                String r = ping();
                runOnUiThread(() -> esito.setText(r));
            }).start();
        });
        col.addView(prova);
        col.addView(esito);
        setContentView(col);
    }

    /** GET /ping col token: dice in chiaro cosa non va. */
    private String ping() {
        try {
            HttpURLConnection c = (HttpURLConnection) new URL(Impostazioni.url(this) + "/ping").openConnection();
            c.setConnectTimeout(5000);
            c.setReadTimeout(5000);
            c.setRequestProperty("Authorization", "Bearer " + Impostazioni.token(this));
            int code = c.getResponseCode();
            c.disconnect();
            if (code == 200) return "Collegato a Uno.";
            if (code == 401) return "Il PC risponde ma rifiuta il token.";
            return "Il PC risponde con errore " + code + ".";
        } catch (Exception e) {
            return "Non raggiungo il PC: è acceso, UNO è avviato e Tailscale è attivo? (" + e.getClass().getSimpleName() + ")";
        }
    }

    private TextView testo(String s, int sp) {
        TextView t = new TextView(this);
        t.setText(s);
        t.setTextColor(Color.parseColor("#E6EDF3"));
        t.setTextSize(TypedValue.COMPLEX_UNIT_SP, sp);
        t.setPadding(0, dp(12), 0, dp(4));
        return t;
    }

    private EditText campo(String valore, int variante) {
        EditText e = new EditText(this);
        e.setText(valore);
        e.setSingleLine(true);
        e.setInputType(InputType.TYPE_CLASS_TEXT | variante);
        e.setTextColor(Color.parseColor("#E6EDF3"));
        return e;
    }

    private int dp(int v) {
        return Math.round(v * getResources().getDisplayMetrics().density);
    }
}
