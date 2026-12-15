@file:Suppress("DEPRECATION")

package uz.jarvis.assistant

import android.Manifest
import android.content.Context
import android.os.Build
import android.telecom.TelecomManager

/** Qo'ng'iroqni boshqarish natijasi. */
sealed class CallResult {
    object Done : CallResult()
    object Unsupported : CallResult()
    object PermissionMissing : CallResult()
    object Failed : CallResult()
}

/**
 * Jiringlayotgan qo'ng'iroqni qabul qilish va rad etish (TelecomManager).
 *
 * Android talablari:
 *  - acceptRingingCall(): Android 8.0 (API 26) va undan yuqori, ANSWER_PHONE_CALLS ruxsati kerak.
 *  - endCall(): Android 9 (API 28) va undan yuqori, ANSWER_PHONE_CALLS ruxsati kerak.
 *
 * Muhim: endCall() jiringlayotgan qo'ng'iroqni rad etadi, lekin jiringlash yo'q bo'lsa FAOL qo'ng'iroqni
 * uzib qo'yadi. Shuning uchun reject() ni faqat qo'ng'iroq hali jiringlayotganini CallMonitor tasdiqlagan
 * paytda chaqiring (DriverModeService shunday qiladi).
 */
object CallController {

    /** Ovozli qabul qilish VA rad etish ikkalasi ham ishlaydimi (Android 9+ va ruxsat berilgan). */
    fun canControl(context: Context): Boolean =
        Build.VERSION.SDK_INT >= Build.VERSION_CODES.P &&
            PermissionHelper.isGranted(context, Manifest.permission.ANSWER_PHONE_CALLS)

    fun accept(context: Context): CallResult {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return CallResult.Unsupported
        if (!PermissionHelper.isGranted(context, Manifest.permission.ANSWER_PHONE_CALLS)) {
            return CallResult.PermissionMissing
        }
        val telecom = context.getSystemService(Context.TELECOM_SERVICE) as? TelecomManager
            ?: return CallResult.Failed
        return try {
            telecom.acceptRingingCall()
            CallResult.Done
        } catch (e: SecurityException) {
            CallResult.PermissionMissing
        } catch (e: Exception) {
            CallResult.Failed
        }
    }

    fun reject(context: Context): CallResult {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.P) return CallResult.Unsupported
        if (!PermissionHelper.isGranted(context, Manifest.permission.ANSWER_PHONE_CALLS)) {
            return CallResult.PermissionMissing
        }
        val telecom = context.getSystemService(Context.TELECOM_SERVICE) as? TelecomManager
            ?: return CallResult.Failed
        return try {
            if (telecom.endCall()) CallResult.Done else CallResult.Failed
        } catch (e: SecurityException) {
            CallResult.PermissionMissing
        } catch (e: Exception) {
            CallResult.Failed
        }
    }
}
