package com.whalespotter.app;

import android.app.job.JobParameters;
import android.app.job.JobService;
import com.chaquo.python.Python;

public class DailySyncJob extends JobService {
    @Override public boolean onStartJob(JobParameters params) {
        new Thread(() -> {
            try {
                Python.getInstance().getModule("mobile")
                    .callAttr("daily_collect", getFilesDir().getAbsolutePath());
            } catch (Exception error) {
                android.util.Log.w("WhaleSpotter", "Daily collection failed", error);
            } finally {
                jobFinished(params, false);
            }
        }).start();
        return true;
    }

    @Override public boolean onStopJob(JobParameters params) { return true; }
}
