@file:Suppress("DEPRECATION")

package uz.jarvis.assistant

import android.Manifest
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.telephony.PhoneStateListener
import android.telephony.TelephonyCallback
import android.telephony.TelephonyManager

/**
 * Kiruvchi qo'ng'iroqni aniqlaydi.
 *
 *  - Holat (jiringlayapti / tugadi): Android 12+ da TelephonyCallback, undan eskisida PhoneStateListener.
 *    Ikkalasi ham READ_PHONE_STATE ruxsatini talab qiladi.
 *  - Raqam: Android 9+ da tizim raqamni faqat READ_CALL_LOG ruxsati bo'lsa beradi. Ruxsat bo'lmasa raqam null
 *    bo'ladi va J.A.R.V.I.S "raqam noma'lum" deydi. Qo'ng'iroq tarixi o'qilmaydi va saqlanmaydi.
 *
 * Faqat haydovchi rejimi (DriverModeService) yoqilgan va foydalanuvchi qo'ng'iroq e'lonini yoqqan paytda ishlaydi.
 * Hamma qaytarma chaqiruvlar asosiy oqimda keladi.
 */
class CallMonitor(
    context: Context,
    /** Qo'ng'iroq jiringlayapti. Raqam ma'lum bo'lsa "+998..." ko'rinishida, aks holda null. */
    private val onRinging: (String?) -> Unit,
    /** Jiringlash tugadi: qabul qilindi, rad etildi yoki o'tkazib yuborildi. */
    private val onRingingStopped: () -> Unit
) {
    private val app: Context = context.applicationContext
    private val handler = Handler(Looper.getMainLooper())

    private var telephony: TelephonyManager? = null
    // Android 12+ turlari eski versiyalarda yuklanmasligi uchun Any sifatida saqlanadi.
    private var modernCallback: Any? = null
    private var legacyListener: Any? = null
    private var numberReceiver: BroadcastReceiver? = null

    private var running = false

    /** Hozir qo'ng'iroq jiringlayaptimi. */
    @Volatile
    var isRinging: Boolean = false
        private set

    private var ringNumber: String? = null

    private val announceRunnable = Runnable {
        if (isRinging) onRinging(ringNumber)
    }

    /** false qaytsa READ_PHONE_STATE yo'q yoki qurilmada telefoniya yo'q. */
    fun start(): Boolean {
        if (running) return true
        if (!PermissionHelper.isGranted(app, Manifest.permission.READ_PHONE_STATE)) return false
        val manager = app.getSystemService(Context.TELEPHONY_SERVICE) as? TelephonyManager ?: return false
        telephony = manager
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) registerModern(manager) else registerLegacy(manager)
        } catch (e: Exception) {
            return false
        }
        registerNumberReceiver()
        running = true
        return true
    }

    fun stop() {
        handler.removeCallbacks(announceRunnable)
        val manager = telephony
        try {
            if (manager != null) {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                    (modernCallback as? TelephonyCallback)?.let { manager.unregisterTelephonyCallback(it) }
                } else {
                    @Suppress("DEPRECATION")
                    (legacyListener as? PhoneStateListener)?.let { manager.listen(it, PhoneStateListener.LISTEN_NONE) }
                }
            }
        } catch (e: Exception) {
            // allaqachon ro'yxatdan o'chirilgan
        }
        numberReceiver?.let {
            try {
                app.unregisterReceiver(it)
            } catch (e: Exception) {
                // ro'yxatdan o'tmagan
            }
        }
        modernCallback = null
        legacyListener = null
        numberReceiver = null
        telephony = null
        isRinging = false
        ringNumber = null
        running = false
    }

    // ---- holat ------------------------------------------------------------------------------------

    private fun registerModern(manager: TelephonyManager) {
        val callback = object : TelephonyCallback(), TelephonyCallback.CallStateListener {
            override fun onCallStateChanged(state: Int) {
                handleState(state, null)
            }
        }
        manager.registerTelephonyCallback(app.mainExecutor, callback)
        modernCallback = callback
    }

    @Suppress("DEPRECATION")
    private fun registerLegacy(manager: TelephonyManager) {
        val listener = object : PhoneStateListener() {
            @Suppress("OVERRIDE_DEPRECATION")
            override fun onCallStateChanged(state: Int, phoneNumber: String?) {
                handleState(state, phoneNumber)
            }
        }
        manager.listen(listener, PhoneStateListener.LISTEN_CALL_STATE)
        legacyListener = listener
    }

    private fun handleState(state: Int, rawNumber: String?) {
        if (state == TelephonyManager.CALL_STATE_RINGING) {
            PhoneNumbers.normalize(rawNumber)?.let { ringNumber = it }
            if (!isRinging) {
                isRinging = true
                // Raqam ba'zan ikkinchi xabarda keladi: qisqa kutamiz.
                handler.removeCallbacks(announceRunnable)
                handler.postDelayed(announceRunnable, NUMBER_WAIT_MS)
            }
        } else {
            handler.removeCallbacks(announceRunnable)
            ringNumber = null
            if (isRinging) {
                isRinging = false
                onRingingStopped()
            }
        }
    }

    // ---- raqam (READ_CALL_LOG bilan) --------------------------------------------------------------

    private fun registerNumberReceiver() {
        if (!PermissionHelper.isGranted(app, Manifest.permission.READ_CALL_LOG)) return
        val receiver = object : BroadcastReceiver() {
            @Suppress("DEPRECATION")
            override fun onReceive(context: Context?, intent: Intent?) {
                val received = intent ?: return
                if (received.action != TelephonyManager.ACTION_PHONE_STATE_CHANGED) return
                if (received.getStringExtra(TelephonyManager.EXTRA_STATE) != TelephonyManager.EXTRA_STATE_RINGING) return
                val number = PhoneNumbers.normalize(received.getStringExtra(TelephonyManager.EXTRA_INCOMING_NUMBER))
                if (number != null) ringNumber = number
            }
        }
        val filter = IntentFilter(TelephonyManager.ACTION_PHONE_STATE_CHANGED)
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                app.registerReceiver(receiver, filter, RECEIVER_EXPORTED_FLAG)
            } else {
                app.registerReceiver(receiver, filter)
            }
            numberReceiver = receiver
        } catch (e: Exception) {
            // raqamsiz davom etamiz
        }
    }

    private companion object {
        const val NUMBER_WAIT_MS = 900L

        /** Context.RECEIVER_EXPORTED qiymati (API 33+): tizim xabarini olish uchun. */
        const val RECEIVER_EXPORTED_FLAG = 2
    }
}
