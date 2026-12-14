package uz.jarvis.assistant

import android.app.Notification
import android.app.RemoteInput

/** Xabar qaysi ilovadan kelgani. Ro'yxatdagi paketlar tanilgan ilovalar, qolgani OTHER. */
enum class MessageSource(
    val displayName: String,
    /** Ovozda o'qilganda to'g'ri eshitilishi uchun ism (masalan, WhatsApp -> "Vatsap"). */
    val spokenName: String,
    val packages: Set<String>
) {
    SMS(
        "SMS", "SMS",
        setOf(
            "com.google.android.apps.messaging",
            "com.samsung.android.messaging",
            "com.android.mms",
            "com.android.messaging"
        )
    ),
    TELEGRAM(
        "Telegram", "Telegram",
        setOf(
            "org.telegram.messenger",
            "org.telegram.messenger.web",
            "org.telegram.plus",
            "org.thunderdog.challegram"
        )
    ),
    WHATSAPP(
        "WhatsApp", "Vatsap",
        setOf("com.whatsapp", "com.whatsapp.w4b")
    ),
    INSTAGRAM(
        "Instagram", "Instagram",
        setOf("com.instagram.android", "com.instagram.lite")
    ),
    OTHER("Boshqa ilova", "", emptySet());

    companion object {
        /** defaultSmsPackage: tizimning standart SMS ilovasi (bo'lsa). */
        fun fromPackage(packageName: String, defaultSmsPackage: String?): MessageSource {
            if (!defaultSmsPackage.isNullOrBlank() && packageName == defaultSmsPackage) return SMS
            for (source in values()) {
                if (source != OTHER && packageName in source.packages) return source
            }
            return OTHER
        }
    }
}

/** Foydalanuvchi tasdiqlagan javobni qaysi yo'l bilan yuborish. */
sealed class ReplyChannel {

    /** Bildirishnomaning o'zidagi "Javob" tugmasi (RemoteInput) orqali: Telegram, WhatsApp, Google Messages va boshqalar. */
    class RemoteInputReply(
        val action: Notification.Action,
        val remoteInput: RemoteInput
    ) : ReplyChannel()

    /** Bildirishnomada telefon raqami ko'ringan SMS uchun to'g'ridan-to'g'ri SMS (SEND_SMS ruxsati kerak). */
    class SmsReply(val phoneNumber: String) : ReplyChannel()

    /** Sinov xabari: hech narsa yuborilmaydi. */
    object Demo : ReplyChannel()

    /** Javob berish yo'li yo'q. */
    object None : ReplyChannel()
}

/**
 * Bitta kelgan xabar. Faqat xotirada, navbat tugagach o'chiriladi (diskka yozilmaydi, internetga yuborilmaydi).
 */
class IncomingMessage(
    val key: String,
    val packageName: String,
    val source: MessageSource,
    /** Ilovaning ko'rinadigan nomi. */
    val appName: String,
    /** Ilovaning ovozda aytiladigan nomi. */
    val spokenAppName: String,
    val sender: String,
    /** Guruh suhbati bo'lsa guruh nomi. */
    val groupTitle: String?,
    val text: String,
    val postedAt: Long,
    val reply: ReplyChannel
) {
    val canReply: Boolean get() = reply !is ReplyChannel.None

    companion object {
        /** "Telefon miyasi" ekranidagi sinov tugmasi uchun. */
        fun demo(): IncomingMessage {
            val now = System.currentTimeMillis()
            return IncomingMessage(
                key = "demo:$now",
                packageName = "uz.jarvis.assistant.demo",
                source = MessageSource.TELEGRAM,
                appName = "Telegram",
                spokenAppName = "Telegram",
                sender = "Xotiningiz",
                groupTitle = null,
                text = "Kechqurun qachon qaytasiz?",
                postedAt = now,
                reply = ReplyChannel.Demo
            )
        }
    }
}
