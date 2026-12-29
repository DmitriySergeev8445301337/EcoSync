package com.ecosync.app

import android.app.Activity
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.widget.Toast
import com.ecosync.app.data.EcoSyncService

/**
 * Transparent 1-frame activity triggered from the persistent EcoSync notification.
 * Android 10-16 only permits reading the clipboard once an Activity window is focused;
 * waits 200ms after focus so Android 16 unlocks ClipboardManager, sends to PC, then closes.
 */
class ClipboardSyncActivity : Activity() {
    private var handled = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        EcoSyncService.start(this)
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (!hasFocus || handled) return
        handled = true
        Handler(Looper.getMainLooper()).postDelayed({
            val sent = EcoSyncService.pushPhoneClipboardToPc(this, force = true)
            Toast.makeText(
                this,
                if (sent != null) "Буфер отправлен на ПК" else "Буфер обмена пуст",
                Toast.LENGTH_SHORT,
            ).show()
            finish()
            @Suppress("DEPRECATION")
            overridePendingTransition(0, 0)
        }, 200L)
    }
}
