package uz.jarvis.assistant

import android.content.Context

/**
 * Ovozli yetkazish sozlamalari. Hammasi faqat shu telefonda saqlanadi.
 * Standart qiymatlar eng ehtiyotkor variant: faqat tanilgan ilovalar (SMS, Telegram, WhatsApp, Instagram).
 */
object VoiceSettings {

    private const val PREFS = "jarvis_voice_prefs"
    private const val KEY_LANGUAGE = "language"
    private const val KEY_OTHER_APPS = "include_other_apps"

    /** Ovozli tanib olish va ovoz chiqarish tillari (BCP-47). Birinchisi standart. */
    val LANGUAGES: List<String> = listOf("uz-UZ", "ru-RU", "en-US")

    fun language(context: Context): String =
        prefs(context).getString(KEY_LANGUAGE, null)?.takeIf { it in LANGUAGES } ?: LANGUAGES[0]

    /** Keyingi tilga o'tadi va yangi qiymatni qaytaradi. */
    fun nextLanguage(context: Context): String {
        val next = LANGUAGES[(LANGUAGES.indexOf(language(context)) + 1) % LANGUAGES.size]
        prefs(context).edit().putString(KEY_LANGUAGE, next).apply()
        return next
    }

    /** Tanilmagan ilovalarning "xabar" turidagi bildirishnomalari ham o'qilsinmi. Standart: yo'q. */
    fun includeOtherApps(context: Context): Boolean =
        prefs(context).getBoolean(KEY_OTHER_APPS, false)

    fun setIncludeOtherApps(context: Context, value: Boolean) {
        prefs(context).edit().putBoolean(KEY_OTHER_APPS, value).apply()
    }

    private fun prefs(context: Context) =
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
}
