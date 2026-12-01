// SPDX-License-Identifier: GPL-3.0-or-later
// Eden NX2: a small "C" badge in the screen corner while the Claude connection is on (shown by
// Nx2FrontService, which stays up while Eden restarts). Two jobs, so Claude can run tests while the
// player is away:
//  - Android lets an app start its screens from the background only while it has a visible
//    window (with "Display over other apps"); the badge is that window, so restart_app and
//    launch_game work with any app in front.
//  - It keeps the screen on (FLAG_KEEP_SCREEN_ON): a game started on a sleeping screen is paused
//    at once. The player turns this off in Claude Lab ("Keep the screen on for Claude").
// It ignores touches and can't take focus.
package io.github.zortos293.lichii.nx2

import android.content.Context
import android.graphics.Color
import android.graphics.PixelFormat
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.WindowManager
import android.widget.TextView
import java.io.File

internal object Nx2LabBadge {
    private var view: View? = null
    private var keptAwake = false

    private fun offFile(context: Context) = File(File(context.filesDir, "nx2-lab"), "screen_awake_off")

    /** "Keep the screen on for Claude" (default on). A file, so both processes agree. */
    fun keepAwake(context: Context): Boolean = !offFile(context).exists()

    fun setKeepAwake(context: Context, on: Boolean) {
        val file = offFile(context)
        if (on) file.delete() else runCatching { file.parentFile?.mkdirs(); file.writeText("off") }
    }

    /** Shows (or updates) the badge; safe to call often, from any thread. */
    fun show(context: Context) {
        val app = context.applicationContext
        Handler(Looper.getMainLooper()).post { showOnMain(app) }
    }

    fun hide(context: Context) {
        val app = context.applicationContext
        Handler(Looper.getMainLooper()).post {
            val manager = app.getSystemService(WindowManager::class.java)
            view?.let { v -> runCatching { manager?.removeView(v) } }
            view = null
        }
    }

    fun isShown(): Boolean = view != null

    private fun showOnMain(app: Context) {
        if (!Nx2BackgroundStart.allowed(app)) return
        val manager = app.getSystemService(WindowManager::class.java) ?: return
        val awake = keepAwake(app)
        if (view != null && awake == keptAwake) return
        view?.let { runCatching { manager.removeView(it) } }
        view = null
        val px = { dp: Float ->
            TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, dp, app.resources.displayMetrics).toInt()
        }
        val badge = TextView(app).apply {
            text = "C"
            setTextColor(Color.WHITE)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 11f)
            gravity = Gravity.CENTER
            background = GradientDrawable().apply {
                shape = GradientDrawable.OVAL
                setColor(Color.argb(150, 217, 119, 87))
            }
            alpha = 0.8f
        }
        @Suppress("DEPRECATION")
        val type = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O)
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
        else WindowManager.LayoutParams.TYPE_PHONE
        var flags = WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
            WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE or
            WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL or
            WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN
        if (awake) flags = flags or WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON
        val params = WindowManager.LayoutParams(px(18f), px(18f), type, flags, PixelFormat.TRANSLUCENT).apply {
            gravity = Gravity.BOTTOM or Gravity.END
            x = px(4f)
            y = px(4f)
        }
        runCatching {
            manager.addView(badge, params)
            view = badge
            keptAwake = awake
        }.onFailure {
            android.util.Log.w("Nx2LabBadge", "Badge could not be shown", it)
        }
    }
}
