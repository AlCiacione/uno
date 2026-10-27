package it.ciacio.uno;

import android.app.Activity;
import android.graphics.Color;
import android.media.AudioTrack;
import android.os.Bundle;
import android.os.SystemClock;
import android.text.InputType;
import android.util.Base64;
import android.util.TypedValue;
import android.view.View;
import android.view.WindowInsets;
import android.view.inputmethod.EditorInfo;
import android.widget.Button;
import android.widget.CompoundButton;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.Switch;
import android.widget.TextView;

import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/**
 * Chat scritta con Uno, per quando non si puo' parlare (biblioteca, cuffie).
 * Voce accesa: la risposta si legge e si sente mentre arriva. Voce spenta: solo
 * testo, e "Ascolta" la fa sentire dopo. Stessa conversazione della voce.
 */
public class ScriviActivity extends Activity {
    private static final int TESTO = Color.parseColor("#E6EDF3"), UNO = Color.parseColor("#7FD4FF");

    private TextView chat;
    private ScrollView scorri;
    private EditText campo;
    private Button invia, ascolta;
    private CompoundButton voce;
    private volatile String ultima = "";
    private volatile boolean annullato;
    private volatile HttpURLConnection conn;
    private volatile AudioTrack traccia;
    private Thread lavoro;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        int pad = dp(12);
        LinearLayout col = new LinearLayout(this);
        col.setOrientation(LinearLayout.VERTICAL);
        col.setBackgroundColor(Color.parseColor("#0B0F14"));
        // Android 15+ disegna sotto barre e tastiera: il margine lo diamo noi.
        col.setOnApplyWindowInsetsListener((v, in) -> {
            android.graphics.Insets i = in.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.ime());
            v.setPadding(i.left + pad, i.top + pad, i.right + pad, i.bottom + pad);
            return WindowInsets.CONSUMED;
        });

        LinearLayout barra = new LinearLayout(this);
        voce = new Switch(this);
        voce.setText("Voce");
        voce.setTextColor(TESTO);
        voce.setChecked(Impostazioni.voceInChat(this));
        voce.setOnCheckedChangeListener((b, on) -> Impostazioni.salvaVoceInChat(this, on));
        barra.addView(voce, new LinearLayout.LayoutParams(0, -2, 1));
        ascolta = new Button(this);
        ascolta.setText("Ascolta");
        ascolta.setEnabled(false);
        ascolta.setOnClickListener(v -> {
            if (occupato()) ferma();
            else avvia(() -> leggi(ultima));
        });
        barra.addView(ascolta);
        col.addView(barra);

        chat = new TextView(this);
        chat.setTextColor(TESTO);
        chat.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
        chat.setText("", TextView.BufferType.SPANNABLE);
        chat.setTextIsSelectable(true);
        scorri = new ScrollView(this);
        scorri.addView(chat);
        col.addView(scorri, new LinearLayout.LayoutParams(-1, 0, 1));

        LinearLayout riga = new LinearLayout(this);
        campo = new EditText(this);
        campo.setHint("Scrivi a Uno…");
        campo.setHintTextColor(Color.GRAY);
        campo.setTextColor(TESTO);
        campo.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_CAP_SENTENCES
                | InputType.TYPE_TEXT_FLAG_MULTI_LINE);
        campo.setMaxLines(4);
        campo.setImeOptions(EditorInfo.IME_ACTION_SEND);
        campo.setOnEditorActionListener((v, azione, e) -> {
            if (azione != EditorInfo.IME_ACTION_SEND) return false;
            manda();
            return true;
        });
        riga.addView(campo, new LinearLayout.LayoutParams(0, -2, 1));
        invia = new Button(this);
        invia.setText("Invia");
        invia.setOnClickListener(v -> {
            if (occupato()) ferma();
            else manda();
        });
        riga.addView(invia);
        col.addView(riga);
        setContentView(col);
        campo.requestFocus();
    }

    @Override
    protected void onDestroy() {
        ferma();
        super.onDestroy();
    }

    // --- Azioni -----------------------------------------------------------------
    private void manda() {
        String testo = campo.getText().toString().trim();
        if (testo.isEmpty()) return;
        campo.setText("");
        aggiungi("\n\nTu: " + testo + "\n", TESTO);
        aggiungi("Uno: ", UNO);
        boolean conVoce = voce.isChecked();
        avvia(() -> chiedi(testo, conVoce));
    }

    private boolean occupato() {
        return lavoro != null && lavoro.isAlive();
    }

    /** Un solo lavoro di rete alla volta; durante, Invia e Ascolta diventano "Stop". */
    private void avvia(Lavoro l) {
        annullato = false;
        stato(true);
        lavoro = new Thread(() -> {
            try {
                l.esegui();
            } catch (Exception e) {
                if (!annullato) runOnUiThread(() -> aggiungi("\n[" + UnoService.messaggio(e) + "]", Color.GRAY));
            } finally {
                AudioTrack t = traccia;
                traccia = null;
                if (t != null) t.release();
                runOnUiThread(() -> stato(false));
            }
        }, "uno-chat");
        lavoro.start();
    }

    private void ferma() {
        annullato = true;
        HttpURLConnection c = conn;
        if (c != null) new Thread(c::disconnect).start();
        AudioTrack t = traccia;
        if (t != null) {
            try {
                t.pause();
                t.flush();
            } catch (IllegalStateException ignorata) {
                // gia' rilasciata
            }
        }
    }

    private void stato(boolean occupato) {
        invia.setText(occupato ? "Stop" : "Invia");
        ascolta.setText(occupato ? "Stop" : "Ascolta");
        ascolta.setEnabled(occupato || !ultima.isEmpty());
    }

    // --- Rete ---------------------------------------------------------------------
    private void chiedi(String testo, boolean conVoce) throws Exception {
        StringBuilder risposta = new StringBuilder();
        flusso("/chiedi", testo, conVoce ? "si" : "no", m -> {
            if (m.has("testo")) {
                String frase = (risposta.length() > 0 ? " " : "") + m.getString("testo");
                risposta.append(frase);
                runOnUiThread(() -> aggiungi(frase, TESTO));
            }
        });
        ultima = risposta.toString();
    }

    private void leggi(String testo) throws Exception {
        flusso("/leggi", testo, null, m -> {});
    }

    /** POST di testo; legge l'NDJSON, suona l'audio che arriva e passa ogni riga a 'riga'. */
    private void flusso(String percorso, String testo, String voceHeader, Riga riga) throws Exception {
        byte[] corpo = testo.getBytes(StandardCharsets.UTF_8);
        HttpURLConnection c = (HttpURLConnection) new URL(Impostazioni.url(this) + percorso).openConnection();
        conn = c;
        // Come nel widget: la musica si mette in pausa mentre Uno parla.
        android.media.AudioManager am = getSystemService(android.media.AudioManager.class);
        android.media.AudioFocusRequest focus = new android.media.AudioFocusRequest.Builder(
                android.media.AudioManager.AUDIOFOCUS_GAIN_TRANSIENT).setAudioAttributes(UnoService.attributi()).build();
        try {
            c.setConnectTimeout(8000);
            c.setReadTimeout(60000);
            c.setRequestMethod("POST");
            c.setDoOutput(true);
            c.setRequestProperty("Content-Type", "text/plain; charset=utf-8");
            c.setRequestProperty("Authorization", "Bearer " + Impostazioni.token(this));
            if (voceHeader != null) c.setRequestProperty("X-Uno-Voce", voceHeader);
            c.setFixedLengthStreamingMode(corpo.length);
            try (OutputStream o = c.getOutputStream()) {
                o.write(corpo);
            }
            int code = c.getResponseCode();
            if (code == 401) throw new IOException("Il PC rifiuta il token: controllalo nell'app UNO.");
            if (code == 409) throw new IOException("Uno sta già rispondendo a un altro dispositivo.");
            if (code != 200) throw new IOException("Errore del PC (" + code + ").");

            long frame = 0;
            try (BufferedReader r = new BufferedReader(new InputStreamReader(c.getInputStream(), StandardCharsets.UTF_8))) {
                String s;
                while (!annullato && (s = r.readLine()) != null) {
                    if (s.isEmpty()) continue;
                    JSONObject m = new JSONObject(s);
                    if (m.has("errore")) throw new IOException(m.getString("errore"));
                    riga.su(m);
                    if (!m.has("audio")) continue;
                    byte[] pcm = Base64.decode(m.getString("audio"), Base64.DEFAULT);
                    if (traccia == null) {
                        am.requestAudioFocus(focus);
                        traccia = UnoService.nuovaVoce();
                        traccia.play();
                        frame += UnoService.silenzioIniziale(traccia);
                    }
                    traccia.write(pcm, 0, pcm.length);
                    frame += pcm.length / 2;
                }
            }
            AudioTrack t = traccia;
            if (t != null && !annullato) {
                t.stop();  // in streaming lascia suonare cio' che e' gia' nel buffer
                while (!annullato && (t.getPlaybackHeadPosition() & 0xFFFFFFFFL) < frame
                        && t.getPlayState() != AudioTrack.PLAYSTATE_STOPPED) {
                    SystemClock.sleep(50);
                }
            }
        } finally {
            am.abandonAudioFocusRequest(focus);
            conn = null;
            c.disconnect();
        }
    }

    // --- Vista --------------------------------------------------------------------
    private void aggiungi(String s, int colore) {
        int da = chat.getText().length();
        chat.append(s);
        android.text.Spannable sp = (android.text.Spannable) chat.getText();
        sp.setSpan(new android.text.style.ForegroundColorSpan(colore), da, da + s.length(), 0);
        scorri.post(() -> scorri.fullScroll(View.FOCUS_DOWN));
    }

    private int dp(int v) {
        return Math.round(v * getResources().getDisplayMetrics().density);
    }

    private interface Lavoro {
        void esegui() throws Exception;
    }

    private interface Riga {
        void su(JSONObject m) throws Exception;
    }
}
