package com.faceplugin.facerecognition

import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat

/** Visible privacy indicator while the managed attendance camera is streamed. */
class LiveFeedIndicatorService : Service() {
    override fun onCreate() {
        super.onCreate()
        val channelId = "tapinx_live_camera"
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            getSystemService(NotificationManager::class.java).createNotificationChannel(
                NotificationChannel(channelId, "Live camera", NotificationManager.IMPORTANCE_LOW).apply {
                    description = "Shown while an administrator views the attendance camera"
                    setShowBadge(false)
                }
            )
        }
        val notification = NotificationCompat.Builder(this, channelId)
            .setSmallIcon(R.drawable.openvision_logo)
            .setContentTitle("TapInX live camera active")
            .setContentText("An authorised administrator is viewing this attendance device")
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setCategory(NotificationCompat.CATEGORY_SERVICE)
            .build()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(4207, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_CAMERA)
        } else startForeground(4207, notification)
    }

    override fun onBind(intent: Intent?): IBinder? = null
}
