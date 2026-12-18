package fr.bcnpisos.app;

import android.app.job.JobInfo;
import android.app.job.JobParameters;
import android.app.job.JobScheduler;
import android.app.job.JobService;
import android.content.ComponentName;
import android.content.Context;

/**
 * Every 30 minutes (when Android allows it: the phone may group the checks when asleep), with a
 * network: looks for new listings and notifies them (Alertes). No permanent connection, no
 * foreground service, no Google service.
 */
public class Veille extends JobService {
    private static final int ID = 1;

    static void planifier(Context c) {
        JobScheduler js = c.getSystemService(JobScheduler.class);
        if (!new Prefs(c).alertes()) {
            js.cancel(ID);
            return;
        }
        if (js.getPendingJob(ID) != null) return;
        js.schedule(new JobInfo.Builder(ID, new ComponentName(c, Veille.class))
                .setPeriodic(30 * 60_000L, 10 * 60_000L)
                .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
                .setPersisted(true)
                .build());
    }

    @Override
    public boolean onStartJob(JobParameters params) {
        new Thread(() -> {
            boolean encore = false;
            try {
                Alertes.verifier(this, false);
            } catch (java.io.IOException e) {
                encore = true;              // network: try again a bit later
            } catch (Exception ignored) {
                // no key yet, wrong key...: the app shows it when opened
            }
            jobFinished(params, encore);
        }).start();
        return true;
    }

    @Override
    public boolean onStopJob(JobParameters params) {
        return true;
    }
}
