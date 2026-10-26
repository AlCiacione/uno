package it.ciacio.uno;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.os.Bundle;
import android.widget.Toast;

/**
 * Activity trasparente aperta dal widget. Esiste perche' un servizio che usa il
 * microfono puo' partire solo con l'app in primo piano: questa lo avvia
 * (o gli dice di interrompere) e si chiude subito, senza mostrare nulla.
 */
public class TapActivity extends Activity {
    private static final int RICHIESTA_MIC = 1;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
            tocca();
        } else {
            requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, RICHIESTA_MIC);
        }
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] permessi, int[] esiti) {
        if (esiti.length > 0 && esiti[0] == PackageManager.PERMISSION_GRANTED) {
            tocca();
        } else {
            Toast.makeText(this, "Senza microfono Uno non ti sente.", Toast.LENGTH_LONG).show();
            chiudi();
        }
    }

    private void tocca() {
        startForegroundService(new Intent(this, UnoService.class).setAction(UnoService.TOCCO));
        chiudi();
    }

    private void chiudi() {
        finish();
        if (android.os.Build.VERSION.SDK_INT >= 34) {
            overrideActivityTransition(OVERRIDE_TRANSITION_CLOSE, 0, 0);
        } else {
            overridePendingTransition(0, 0);
        }
    }
}
