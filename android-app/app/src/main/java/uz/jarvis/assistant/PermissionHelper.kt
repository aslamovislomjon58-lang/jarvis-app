package uz.jarvis.assistant

import android.Manifest
import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.provider.Settings
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat

/** Bitta ruxsatning joriy holati. */
enum class PermState {
    /** Foydalanuvchi ruxsat bergan. */
    GRANTED,

    /** Berilmagan, lekin tizim dialogi bilan yana so'rash mumkin. */
    CAN_ASK,

    /** Foydalanuvchi "qayta so'ramang" degan: faqat tizim sozlamalaridan yoqiladi. */
    NEEDS_SETTINGS
}

/** J.A.R.V.I.S so'raydigan ruxsatning tavsifi: nima uchun kerakligi foydalanuvchiga ko'rsatiladi. */
data class PermSpec(
    val permission: String,
    val title: String,
    val reason: String
)

data class PermInfo(
    val spec: PermSpec,
    val state: PermState
) {
    val granted: Boolean get() = state == PermState.GRANTED
}

/**
 * Ruxsatlar bilan ishlaydigan yagona joy.
 *
 * Qoida: bu obyekt hech qachon ruxsatni o'zi so'ramaydi va hech qanday shaxsiy ma'lumot o'qimaydi.
 * U faqat holatni tekshiradi. So'rovni foydalanuvchi tugmani bosgandan keyin Activity o'zi ishga tushiradi.
 */
object PermissionHelper {

    private const val PREFS = "jarvis_permission_state"
    private const val KEY_ASKED_PREFIX = "asked_"

    /** 1-bosqichda ilova so'ray oladigan ruxsatlar (hammasi AndroidManifest.xml da e'lon qilingan). */
    val SPECS: List<PermSpec> = listOf(
        PermSpec(
            Manifest.permission.CALL_PHONE,
            "Qo'ng'iroq qilish",
            "Siz tasdiqlagan rejada qo'ng'iroq bo'lsa, J.A.R.V.I.S raqamni terib beradi. Tasdiqsiz hech kimga qo'ng'iroq qilinmaydi."
        ),
        PermSpec(
            Manifest.permission.SEND_SMS,
            "SMS yuborish",
            "Siz tasdiqlagan rejada SMS bo'lsa, xabarni yuboradi. SMS'lar o'qilmaydi, faqat yuboriladi."
        ),
        PermSpec(
            Manifest.permission.RECORD_AUDIO,
            "Mikrofon",
            "Ovozli buyruq berish uchun. Mikrofon faqat siz tugmani bosganingizda ishlatiladi."
        )
    )

    // ---- tekshirish funksiyalari -------------------------------------------------------------

    fun isGranted(context: Context, permission: String): Boolean =
        ContextCompat.checkSelfPermission(context, permission) == PackageManager.PERMISSION_GRANTED

    /** Berilmagan ruxsatlar ro'yxati (so'rashdan oldin qaysilari yetishmasligini bilish uchun). */
    fun missing(context: Context, permissions: Collection<String>): List<String> =
        permissions.filter { !isGranted(context, it) }

    fun stateOf(activity: Activity, permission: String): PermState {
        if (isGranted(activity, permission)) return PermState.GRANTED
        val askedBefore = prefs(activity).getBoolean(KEY_ASKED_PREFIX + permission, false)
        val systemWillShowDialog = ActivityCompat.shouldShowRequestPermissionRationale(activity, permission)
        return if (askedBefore && !systemWillShowDialog) PermState.NEEDS_SETTINGS else PermState.CAN_ASK
    }

    fun snapshot(activity: Activity): List<PermInfo> =
        SPECS.map { PermInfo(it, stateOf(activity, it.permission)) }

    // ---- so'rov natijasini eslab qolish -------------------------------------------------------

    /** Tizim dialogi yopilgandan keyin chaqiriladi: "bu ruxsat bir marta so'ralgan" deb belgilaydi. */
    fun markAsked(context: Context, permissions: Collection<String>) {
        val editor = prefs(context).edit()
        for (p in permissions) editor.putBoolean(KEY_ASKED_PREFIX + p, true)
        editor.apply()
    }

    // ---- sozlamalar ekranlarini ochish ---------------------------------------------------------

    /** Berilgan ilovaning (default: J.A.R.V.I.S'ning o'zi) tizim sozlamalari sahifasini ochadi. */
    fun openAppSettings(activity: Activity, packageName: String = activity.packageName) {
        val intent = Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", packageName, null))
        try {
            activity.startActivity(intent)
        } catch (e: ActivityNotFoundException) {
            // bu qurilmada sozlamalar sahifasi yo'q
        }
    }

    fun openAccessibilitySettings(activity: Activity) {
        try {
            activity.startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
        } catch (e: ActivityNotFoundException) {
            // bu qurilmada Accessibility sozlamalari yo'q
        }
    }

    private fun prefs(context: Context) =
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

fun isNotificationAccessGranted(context: android.content.Context): Boolean {
    val enabledListeners = android.provider.Settings.Secure.getString(
        context.contentResolver,
        "enabled_notification_listeners"
    ) ?: return false
    return enabledListeners.contains(context.packageName)
}
}
