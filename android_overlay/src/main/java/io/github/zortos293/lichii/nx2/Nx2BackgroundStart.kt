// SPDX-License-Identifier: GPL-3.0-or-later
// Eden NX2: starting Eden's screens from the background for the Claude Lab (restart_app,
// launch_game, bringing the game screen forward).
//
// Android blocks an activity start from an app that has no visible window. The exemption is the
// "Display over other apps" permission (SYSTEM_ALERT_WINDOW); since Android 15 the app must also
// show an overlay window at the moment of the start. So, when the permission is granted, a 1x1
// transparent, untouchable overlay window is shown for a few seconds around the start.
package io.github.zortos293.lichii.nx2

import android.app.ActivityManager
import android.content.Context
import android.content.Intent
import android.graphics.PixelFormat
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.view.Gravity
import android.view.View
import android.view.WindowManager
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

internal object Nx2BackgroundStart {
    private const val OVERLAY_MS = 4000L

    fun allowed(context: Context): Boolean =
        Build.VERSION.SDK_INT < Build.VERSION_CODES.M || Settings.canDrawOverlays(context)

    /** One line for status and tool replies. */
    fun describe(context: Context): String =
        if (allowed(context)) "allowed (Display over other apps granted)"
        else "not allowed: Eden can only start itself while it is on screen. Grant Settings > Apps > " +
            "Eden > Display over other apps"

    /** Runs [start] while a tiny overlay window is shown (when the permission allows it). */
    fun <T> withOverlay(context: Context, start: () -> T): T {
        val app = context.applicationContext
        if (!allowed(app)) return start()
        val main = Handler(Looper.getMainLooper())
        val manager = app.getSystemService(WindowManager::class.java) ?: return start()
        var view: View? = null
        val shown = CountDownLatch(1)
        main.post {
            runCatching {
                val v = View(app)
                @Suppress("DEPRECATION")
                val type = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O)
                    WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
                else WindowManager.LayoutParams.TYPE_PHONE
                val params = WindowManager.LayoutParams(1, 1, type,
                    WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                        WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE or
                        WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL,
                    PixelFormat.TRANSLUCENT).apply { gravity = Gravity.TOP or Gravity.START }
                manager.addView(v, params)
                view = v
            }
            shown.countDown()
        }
        if (Looper.myLooper() != Looper.getMainLooper()) {
            shown.await(1, TimeUnit.SECONDS)
            Thread.sleep(150) // let the window become visible before starting
        }
        try {
            return start()
        } finally {
            main.postDelayed({ view?.let { runCatching { manager.removeView(it) } } }, OVERLAY_MS)
        }
    }

    private fun inLabProcess(): Boolean {
        val name = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) android.app.Application.getProcessName()
        else runCatching { java.io.File("/proc/self/cmdline").readText().trimEnd('\u0000') }.getOrDefault("")
        return name.endsWith(Nx2FrontService.PROCESS_SUFFIX)
    }

    /** Hands the start to the Claude connection's process, which owns the visible Lab badge
     *  (Android 15 grants the background-start exemption to the process with the window). */
    private fun viaLabProcess(context: Context, action: String, intent: Intent?): Boolean {
        if (inLabProcess() || !runCatching { Nx2Bridge.isEnabled() }.getOrDefault(false) || !allowed(context)) return false
        return runCatching {
            context.startService(Intent(context, Nx2FrontService::class.java).setAction(action)
                .apply { if (intent != null) putExtra(Nx2FrontService.EXTRA_SCREEN, intent) })
            true
        }.getOrDefault(false)
    }

    fun startActivity(context: Context, intent: Intent) {
        if (viaLabProcess(context, Nx2FrontService.ACTION_START_SCREEN, intent)) return
        withOverlay(context) { context.startActivity(intent) }
    }

    /** Brings Eden's task (the game screen's if there is one) to the front. */
    fun bringToFront(context: Context): String {
        if (viaLabProcess(context, Nx2FrontService.ACTION_BRING_TO_FRONT, null)) return "asked the Lab process"
        return bringToFrontHere(context)
    }

    private fun bringToFrontHere(context: Context): String = withOverlay(context) {
        runCatching {
            val manager = context.getSystemService(ActivityManager::class.java) ?: return@runCatching "no ActivityManager"
            val task = manager.appTasks.firstOrNull {
                it.taskInfo.topActivity?.className?.endsWith("EmulationActivity") == true
            } ?: manager.appTasks.firstOrNull() ?: return@runCatching "no task"
            task.moveToFront()
            "moved " + (task.taskInfo.topActivity?.shortClassName ?: "?")
        }.getOrElse { "failed: ${it.javaClass.simpleName}: ${it.message}" }
    }
}
