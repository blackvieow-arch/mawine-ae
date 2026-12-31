package app.aemu.ui

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.RectF
import android.view.MotionEvent
import android.view.View
import app.aemu.core.SkinTheme

/**
 * Draws the phone frame of an `.aetheme` skin over the guest screen and turns touches on the body's buttons
 * (`skinKeys`) into key down/up events. Touches inside the screen rectangle are passed through to the view below.
 */
@SuppressLint("ViewConstructor")
class SkinLayerView(ctx: Context, private val theme: SkinTheme) : View(ctx) {
    var onKey: ((String, Boolean) -> Unit)? = null

    var frameRect: RectF = RectF()
        set(v) { field = v; screenRect = RectF(
            v.left + v.width() * theme.screen.left, v.top + v.height() * theme.screen.top,
            v.left + v.width() * theme.screen.right, v.top + v.height() * theme.screen.bottom); invalidate() }

    private var screenRect = RectF()
    private var active: String? = null
    private var activeRect = RectF()
    private val paint = Paint(Paint.FILTER_BITMAP_FLAG or Paint.ANTI_ALIAS_FLAG)

    override fun onDraw(canvas: Canvas) {
        if (frameRect.isEmpty) return
        canvas.drawBitmap(theme.bitmap, null, frameRect, paint)
    }

    private fun keyRect(area: RectF, out: RectF) {
        val f = frameRect
        out.set(
            f.left + f.width() * area.left, f.top + f.height() * area.top,
            f.left + f.width() * area.right, f.top + f.height() * area.bottom,
        )
    }

    override fun onTouchEvent(event: MotionEvent): Boolean {
        when (event.actionMasked) {
            MotionEvent.ACTION_DOWN -> {
                if (screenRect.contains(event.x, event.y)) return false
                // keys are tested in the order they appear in the theme (the last one wins on overlap)
                var found: String? = null
                for (k in theme.keys) {
                    keyRect(k.area, activeRect)
                    if (activeRect.contains(event.x, event.y)) found = k.key
                }
                val key = found ?: return false
                active = key
                performHapticFeedback(android.view.HapticFeedbackConstants.VIRTUAL_KEY)
                onKey?.invoke(key, true)
                return true
            }
            MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                active?.let { onKey?.invoke(it, false); active = null; return true }
                return false
            }
            MotionEvent.ACTION_MOVE -> return active != null
        }
        return active != null
    }
}
