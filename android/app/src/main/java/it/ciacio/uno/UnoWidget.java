package it.ciacio.uno;

import android.app.PendingIntent;
import android.appwidget.AppWidgetManager;
import android.appwidget.AppWidgetProvider;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.widget.RemoteViews;

/** Widget 1x1: un pallino che cambia colore con lo stato; il tocco avvia UnoService. */
public class UnoWidget extends AppWidgetProvider {

    @Override
    public void onUpdate(Context ctx, AppWidgetManager mgr, int[] ids) {
        mgr.updateAppWidget(ids, viste(ctx, UnoService.stato));
    }

    /** Ridisegna tutti i widget col colore dello stato (chiamata dal servizio). */
    static void aggiorna(Context ctx, UnoService.Stato stato) {
        AppWidgetManager mgr = AppWidgetManager.getInstance(ctx);
        mgr.updateAppWidget(new ComponentName(ctx, UnoWidget.class), viste(ctx, stato));
    }

    private static RemoteViews viste(Context ctx, UnoService.Stato stato) {
        RemoteViews v = new RemoteViews(ctx.getPackageName(), R.layout.widget);
        int orb;
        switch (stato) {
            case ASCOLTO: orb = R.drawable.orb_ascolto; break;
            case PENSA: orb = R.drawable.orb_pensa; break;
            case PARLA: orb = R.drawable.orb_parla; break;
            default: orb = R.drawable.orb_pronto;
        }
        v.setImageViewResource(R.id.orb, orb);
        // Il tocco avvia direttamente il servizio: nessuna activity, nessuno schermo nero.
        Intent tocco = new Intent(ctx, UnoService.class).setAction(UnoService.TOCCO);
        v.setOnClickPendingIntent(R.id.orb, PendingIntent.getForegroundService(
                ctx, 0, tocco, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT));
        return v;
    }
}
