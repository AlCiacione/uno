package it.ciacio.uno;

import android.Manifest;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.Service;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.pm.ServiceInfo;
import android.media.AudioAttributes;
import android.media.AudioFocusRequest;
import android.media.AudioFormat;
import android.media.AudioManager;
import android.media.AudioRecord;
import android.media.AudioTrack;
import android.media.MediaRecorder;
import android.media.ToneGenerator;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.SystemClock;
import android.util.Base64;
import android.widget.Toast;

import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.ConnectException;
import java.net.HttpURLConnection;
import java.net.SocketTimeoutException;
import java.net.URL;
import java.net.UnknownHostException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;

/**
 * Un turno di conversazione con Uno: ascolto (fine automatica sul silenzio),
 * invio al PC, riproduzione della risposta mentre arriva.
 * Tocco del widget: da fermo avvia l'ascolto; mentre ascolta invia subito;
 * mentre pensa o parla interrompe.
 */
public class UnoService extends Service {
    static final String TOCCO = "it.ciacio.uno.TOCCO";

    enum Stato { PRONTO, ASCOLTO, PENSA, PARLA }

    static volatile Stato stato = Stato.PRONTO;

    private static final int SR_MIC = 16000, SR_VOCE = 24000, BLOCCO = 512;  // 512 campioni = 32 ms
    private static final int SILENZIO_MS = 600, MAX_ATTESA_MS = 8000, MAX_PARLATO_MS = 30000;
    private static final double SOGLIA_MIN = 0.008;  // RMS minimo del parlato (sorgente senza AGC: il caso piu' basso)
    private static final String CANALE = "uno";

    private volatile boolean annullato, inviaOra;
    private volatile HttpURLConnection conn;
    private volatile AudioTrack voce;
    private Thread lavoro;
    private final Handler main = new Handler(Looper.getMainLooper());

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        // Avviato direttamente dal tocco sul widget: Android consente a un servizio
        // in primo piano col microfono di partire dallo sfondo se nasce da
        // un'interazione con un widget. startForeground e' obbligatorio entro
        // pochi secondi da ogni startForegroundService, anche quando il tocco
        // serve solo a interrompere.
        boolean mic = checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED;
        try {
            startForeground(1, notifica("Uno"), mic
                    ? ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE | ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK
                    : ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK);
        } catch (SecurityException e) {
            mic = false;  // il sistema non ha concesso il microfono da qui
        }
        if (!mic && (lavoro == null || !lavoro.isAlive())) {
            avvisa("Apri l'app UNO e concedi il microfono.");
            stopForeground(STOP_FOREGROUND_REMOVE);
            stopSelf();
            return START_NOT_STICKY;
        }
        if (stato == Stato.ASCOLTO) {
            inviaOra = true;
        } else if (lavoro != null && lavoro.isAlive()) {
            interrompi();
            new Thread(() -> bip(ToneGenerator.TONE_PROP_ACK)).start();  // conferma udibile dell'interruzione
        } else {
            annullato = inviaOra = false;
            lavoro = new Thread(this::ciclo, "uno");
            lavoro.start();
        }
        return START_NOT_STICKY;
    }

    // --- Ciclo: ascolto -> richiesta -> voce ----------------------------------
    private void ciclo() {
        AudioManager am = getSystemService(AudioManager.class);
        AudioFocusRequest focus = new AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT)
                .setAudioAttributes(attributi()).build();
        am.requestAudioFocus(focus);  // mette in pausa la musica finche' si parla
        try {
            bip(ToneGenerator.TONE_PROP_BEEP);
            imposta(Stato.ASCOLTO, "Ti ascolto…");
            byte[] wav = registra();
            if (wav == null || annullato) return;
            imposta(Stato.PENSA, "Ci penso…");
            chiedi(wav);
        } catch (Exception e) {
            if (!annullato) {
                bip(ToneGenerator.TONE_PROP_NACK);
                avvisa(messaggio(e));
            }
        } finally {
            AudioTrack v = voce;
            voce = null;
            if (v != null) v.release();
            am.abandonAudioFocusRequest(focus);
            imposta(Stato.PRONTO, null);
            stopForeground(STOP_FOREGROUND_REMOVE);
            stopSelf();
        }
    }

    /** PCM dal microfono finche' non segue ~1 s di silenzio al parlato; WAV, o null se non si e' detto nulla. */
    private byte[] registra() throws IOException {
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            throw new SecurityException("RECORD_AUDIO revocato");
        }
        int min = AudioRecord.getMinBufferSize(SR_MIC, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT);
        AudioRecord mic = new AudioRecord(Impostazioni.sorgente(this), SR_MIC,
                AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, Math.max(min, BLOCCO * 16));
        ByteArrayOutputStream pcm = new ByteArrayOutputStream();
        ByteBuffer bytes = ByteBuffer.allocate(BLOCCO * 2).order(ByteOrder.LITTLE_ENDIAN);
        short[] buf = new short[BLOCCO];
        long t0 = SystemClock.elapsedRealtime(), ultimaVoce = t0;
        double fondo = 0;
        int nFondo = 0;
        boolean parlato = false;
        mic.startRecording();
        try {
            while (!annullato && !inviaOra) {
                int n = mic.read(buf, 0, BLOCCO);
                if (n <= 0) throw new IOException("Microfono non disponibile.");
                double somma = 0;
                bytes.clear();
                for (int i = 0; i < n; i++) {
                    somma += (double) buf[i] * buf[i];
                    bytes.putShort(buf[i]);
                }
                pcm.write(bytes.array(), 0, n * 2);
                double rms = Math.sqrt(somma / n) / 32768.0;
                long ora = SystemClock.elapsedRealtime();
                // VAD a energia: soglia sopra il rumore di fondo dei primi 300 ms.
                if (ora - t0 < 300) {
                    fondo += rms;
                    nFondo++;
                    continue;
                }
                if (rms > Math.max(SOGLIA_MIN, fondo / Math.max(nFondo, 1) * 3)) {
                    parlato = true;
                    ultimaVoce = ora;
                }
                if (parlato && ora - ultimaVoce > SILENZIO_MS) break;
                if (!parlato && ora - t0 > MAX_ATTESA_MS) return null;
                if (ora - t0 > MAX_PARLATO_MS) break;
            }
        } finally {
            mic.stop();
            mic.release();
        }
        // Un tocco durante l'ascolto invia anche se il VAD non ha sentito niente (voce bassa).
        if (annullato || (!parlato && !inviaOra)) return null;
        return wav(pcm.toByteArray());
    }

    /** POST dell'audio; legge le righe NDJSON e suona ogni frase appena arriva. */
    private void chiedi(byte[] wav) throws Exception {
        HttpURLConnection c = (HttpURLConnection) new URL(Impostazioni.url(this) + "/chiedi").openConnection();
        conn = c;
        try {
            c.setConnectTimeout(8000);
            c.setReadTimeout(60000);
            c.setRequestMethod("POST");
            c.setDoOutput(true);
            c.setRequestProperty("Content-Type", "audio/wav");
            c.setRequestProperty("Authorization", "Bearer " + Impostazioni.token(this));
            c.setFixedLengthStreamingMode(wav.length);
            try (OutputStream o = c.getOutputStream()) {
                o.write(wav);
            }
            int code = c.getResponseCode();
            if (code == 401) throw new IOException("Il PC rifiuta il token: controllalo nell'app UNO.");
            if (code == 409) throw new IOException("Uno sta già rispondendo a un altro dispositivo.");
            if (code != 200) throw new IOException("Errore del PC (" + code + ").");

            long frame = 0;
            try (BufferedReader r = new BufferedReader(new InputStreamReader(c.getInputStream(), StandardCharsets.UTF_8))) {
                String riga;
                while (!annullato && (riga = r.readLine()) != null) {
                    if (riga.isEmpty()) continue;
                    JSONObject m = new JSONObject(riga);
                    if (m.has("errore")) throw new IOException(m.getString("errore"));
                    if (!m.has("audio")) continue;
                    byte[] pcm = Base64.decode(m.getString("audio"), Base64.DEFAULT);
                    if (voce == null) {
                        voce = nuovaVoce();
                        voce.play();
                        frame += silenzioIniziale(voce);
                        imposta(Stato.PARLA, null);
                    }
                    if (m.has("testo")) nota(m.getString("testo"));  // le righe di seguito portano solo audio
                    // write() blocca finche' c'e' posto nel buffer: la lettura segue il ritmo della voce.
                    voce.write(pcm, 0, pcm.length);
                    frame += pcm.length / 2;
                }
            }
            AudioTrack v = voce;
            if (v != null && !annullato) {
                v.stop();  // in streaming lascia suonare cio' che e' gia' nel buffer
                while (!annullato && (v.getPlaybackHeadPosition() & 0xFFFFFFFFL) < frame
                        && v.getPlayState() != AudioTrack.PLAYSTATE_STOPPED) {
                    SystemClock.sleep(50);
                }
            }
        } finally {
            conn = null;
            c.disconnect();
        }
    }

    private void interrompi() {
        annullato = true;
        HttpURLConnection c = conn;
        if (c != null) new Thread(c::disconnect).start();  // niente rete sul main thread
        AudioTrack v = voce;
        if (v != null) {
            try {
                v.pause();
                v.flush();
            } catch (IllegalStateException ignorata) {
                // gia' rilasciata dal ciclo
            }
        }
    }

    // --- Audio ------------------------------------------------------------------
    static AudioAttributes attributi() {
        return new AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_ASSISTANT)
                .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                .build();
    }

    /** 300 ms di silenzio in testa: l'uscita audio (cuffie Bluetooth soprattutto) si
     *  sveglia mangiando l'inizio di cio' che suona. Nel widget lo copriva il bip. */
    static int silenzioIniziale(AudioTrack t) {
        byte[] zeri = new byte[SR_VOCE * 3 / 10 * 2];
        t.write(zeri, 0, zeri.length);
        return zeri.length / 2;
    }

    static AudioTrack nuovaVoce() {
        AudioFormat fmt = new AudioFormat.Builder()
                .setSampleRate(SR_VOCE)
                .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                .build();
        int min = AudioTrack.getMinBufferSize(SR_VOCE, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT);
        return new AudioTrack.Builder()
                .setAudioAttributes(attributi())
                .setAudioFormat(fmt)
                .setBufferSizeInBytes(min * 2)
                .setTransferMode(AudioTrack.MODE_STREAM)
                .build();
    }

    /** Intestazione WAV (PCM 16 bit mono 16 kHz) davanti ai campioni. */
    private static byte[] wav(byte[] pcm) {
        ByteBuffer b = ByteBuffer.allocate(44 + pcm.length).order(ByteOrder.LITTLE_ENDIAN);
        b.put("RIFF".getBytes(StandardCharsets.US_ASCII)).putInt(36 + pcm.length)
                .put("WAVEfmt ".getBytes(StandardCharsets.US_ASCII)).putInt(16)
                .putShort((short) 1).putShort((short) 1).putInt(SR_MIC).putInt(SR_MIC * 2)
                .putShort((short) 2).putShort((short) 16)
                .put("data".getBytes(StandardCharsets.US_ASCII)).putInt(pcm.length).put(pcm);
        return b.array();
    }

    private static void bip(int tono) {
        ToneGenerator tg = new ToneGenerator(AudioManager.STREAM_MUSIC, 60);
        tg.startTone(tono, 120);
        SystemClock.sleep(150);  // finisce prima che parta il microfono
        tg.release();
    }

    // --- Stato, notifica, messaggi ------------------------------------------------
    private void imposta(Stato s, String testo) {
        stato = s;
        UnoWidget.aggiorna(this, s);
        if (testo != null) nota(testo);
    }

    /** Aggiorna il testo della notifica; senza permesso (Android 13+) la notifica resta muta, il servizio no. */
    private void nota(String testo) {
        if (checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED) {
            getSystemService(NotificationManager.class).notify(1, notifica(testo));
        }
    }

    private Notification notifica(String testo) {
        NotificationManager nm = getSystemService(NotificationManager.class);
        if (nm.getNotificationChannel(CANALE) == null) {
            nm.createNotificationChannel(new NotificationChannel(CANALE, "Uno", NotificationManager.IMPORTANCE_LOW));
        }
        return new Notification.Builder(this, CANALE)
                .setSmallIcon(R.drawable.ic_uno_fg)
                .setContentTitle("Uno")
                .setContentText(testo)
                .setStyle(new Notification.BigTextStyle().bigText(testo))
                .setOnlyAlertOnce(true)
                .setOngoing(true)
                .build();
    }

    private void avvisa(String testo) {
        main.post(() -> Toast.makeText(this, testo, Toast.LENGTH_LONG).show());
    }

    static String messaggio(Exception e) {
        if (e instanceof UnknownHostException || e instanceof ConnectException || e instanceof SocketTimeoutException) {
            return "Non raggiungo Uno: il PC è acceso e Tailscale è attivo?";
        }
        if (e instanceof SecurityException) return "Serve il permesso del microfono.";
        return e.getMessage() != null ? e.getMessage() : e.toString();
    }
}
