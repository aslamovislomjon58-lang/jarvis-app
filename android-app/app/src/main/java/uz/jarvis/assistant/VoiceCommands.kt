package uz.jarvis.assistant

import java.util.Locale

/** Haydovchi ovozda aytgan qisqa buyruq. */
enum class VoiceCommand { YES, NO, READ, RETRY, UNKNOWN }

/**
 * Tanib olingan gapni buyruqqa aylantiradi (o'zbek lotin/kirill, rus va ingliz so'zlari).
 * Android API'lariga bog'liq emas, shuning uchun alohida sinab ko'rish mumkin.
 */
object VoiceCommands {

    // Tekshirish tartibi muhim: "o'qib ber" ichida "ber" bor, "bermang" esa rad etish.
    // Shuning uchun avval NO, keyin READ, RETRY va oxirida YES tekshiriladi.
    private val NO_PHRASES = setOf(
        "yo'q", "yoq", "yo'k", "yok", "kerak emas", "kerakmas", "kerak yo'q",
        "bekor", "bekor qil", "bekor qiling", "to'xta", "to'xtang",
        "berma", "bermang", "yubormang", "yuborma",
        "no", "nope", "cancel", "stop",
        "нет", "не надо", "не нужно", "отмена", "стоп"
    )

    private val READ_PHRASES = setOf(
        "o'qi", "o'qib", "o'qing", "o'qib ber", "o'qib bering", "matn", "matnni", "matnini",
        "read", "read it",
        "читай", "прочитай", "прочти", "прочитать"
    )

    private val RETRY_PHRASES = setOf(
        "qayta", "qaytadan", "yana", "boshqatdan", "boshidan",
        "again", "retry",
        "повтори", "ещё раз", "еще раз", "заново"
    )

    private val YES_PHRASES = setOf(
        "ha", "xa", "ҳа", "ха", "xop", "xo'p", "xo'p bo'ladi", "albatta", "marhamat",
        "ok", "okey", "okay", "yes", "yeah", "sure",
        "yubor", "yuboring", "yubora qol", "jo'nat", "jo'nating",
        "javob ber", "javob bering", "ber", "bering", "tasdiqlayman", "tasdiqla", "to'g'ri",
        "да", "давай", "ага", "конечно", "отправляй", "отправь", "албатта"
    )

    /** Kichik harf, bir xil apostrof, tinish belgilarsiz va bitta bo'shliqli ko'rinish. */
    fun normalize(raw: String): String {
        val sb = StringBuilder(raw.length)
        for (ch in raw.lowercase(Locale.ROOT)) {
            when {
                ch == '\'' || ch == '\u2019' || ch == '\u02BB' || ch == '\u02BC' || ch == '`' || ch == '\u2018' ->
                    sb.append('\'')
                ch.isLetterOrDigit() -> sb.append(ch)
                else -> sb.append(' ')
            }
        }
        return sb.toString().trim().replace(Regex("\\s+"), " ")
    }

    fun parse(raw: String): VoiceCommand {
        val padded = " " + normalize(raw) + " "
        fun hits(phrases: Set<String>): Boolean = phrases.any { padded.contains(" $it ") }
        return when {
            hits(NO_PHRASES) -> VoiceCommand.NO
            hits(READ_PHRASES) -> VoiceCommand.READ
            hits(RETRY_PHRASES) -> VoiceCommand.RETRY
            hits(YES_PHRASES) -> VoiceCommand.YES
            else -> VoiceCommand.UNKNOWN
        }
    }

    /** Tanib olish bir nechta variant qaytaradi: birinchi tushunarli buyruq olinadi. */
    fun parseAny(candidates: List<String>): VoiceCommand {
        for (candidate in candidates) {
            val command = parse(candidate)
            if (command != VoiceCommand.UNKNOWN) return command
        }
        return VoiceCommand.UNKNOWN
    }

    /** Javob matni o'rniga aytilgan qisqa "yo'q / bekor" (ko'pi bilan 2 so'z). */
    fun isCancelPhrase(raw: String): Boolean {
        val words = normalize(raw).split(' ').filter { it.isNotEmpty() }
        return words.isNotEmpty() && words.size <= 2 && parse(raw) == VoiceCommand.NO
    }
}

/** Haydovchiga aytiladigan qisqa gaplar. */
object SpokenText {

    const val ASK_REPLY = "Javob beraymi?"
    const val ASK_DICTATION = "Javobingizni ayting."
    const val DID_NOT_UNDERSTAND = "Tushunmadim. Ha yoki yo'q, deng."
    const val DID_NOT_HEAR = "Eshitmadim."
    const val NO_ANSWER = "Javob olinmadi."
    const val OK = "Xo'p."
    const val CANCELLED = "Bekor qilindi."
    const val SENT = "Yuborildi."
    const val SEND_FAILED = "Yuborib bo'lmadi."
    const val NO_CHANNEL = "Bu xabarga bu yerdan javob berib bo'lmaydi."
    const val NO_SMS_PERMISSION = "SMS yuborish uchun ruxsat berilmagan."
    const val RECOGNIZER_UNAVAILABLE = "Ovozli tanib olish ishlamayapti."

    private val URL_REGEX = Regex("https?://\\S+|www\\.\\S+")
    private val EMOJI_REGEX = Regex("[\\p{So}\\u200d\\ufe0f\\u20e3]")
    private val SPACES_REGEX = Regex("\\s+")

    /** TTS uchun: havola va emojilarni olib tashlaydi, uzun matnni qisqartiradi ("..." ishlatmaydi). */
    fun sanitize(raw: String, maxChars: Int): String {
        var s = URL_REGEX.replace(raw, " havola ")
        s = EMOJI_REGEX.replace(s, " ")
        s = SPACES_REGEX.replace(s, " ").trim()
        if (s.length > maxChars) {
            s = s.substring(0, maxChars)
            if (s.isNotEmpty() && Character.isHighSurrogate(s.last())) s = s.dropLast(1)
            val cut = s.lastIndexOf(' ')
            if (cut > maxChars / 2) s = s.substring(0, cut)
            s = s.trimEnd() + " va hokazo"
        }
        return s
    }

    /** "Telegramdan xabar keldi. Yuboruvchi: Xotiningiz. Javob beraymi?" */
    fun announcement(appSpoken: String, sender: String, groupTitle: String?, canReply: Boolean): String {
        val app = sanitize(appSpoken, 40).ifBlank { "Noma'lum ilova" }
        val who = sanitize(sender, 60).ifBlank { "noma'lum" }
        val group = if (groupTitle == null) "" else sanitize(groupTitle, 60)

        val sb = StringBuilder()
        sb.append(app).append("dan xabar keldi. ")
        if (group.isNotEmpty()) sb.append("Guruh: ").append(group).append(". ")
        sb.append("Yuboruvchi: ").append(who).append(".")
        sb.append(if (canReply) " $ASK_REPLY" else " $NO_CHANNEL")
        return sb.toString()
    }

    fun messageBody(text: String): String = "Xabar: " + sanitize(text, 300)

    fun confirmReply(text: String): String = "Siz aytdingiz: " + sanitize(text, 300) + ". Yuboraymi?"
}

/** Qoidalar: qaysi xabarni "o'zimniki" deb hisoblash. */
object MessageRules {

    /**
     * MessagingStyle'da yuboruvchisi bo'sh xabar qurilma egasining o'zi yozgan xabar hisoblanadi.
     * Yuboruvchi nomi "self" nom bilan bir xil bo'lsa ham o'zimniki.
     */
    fun isOwnMessage(sender: String?, selfName: String?): Boolean {
        if (sender.isNullOrBlank()) return true
        return selfName != null && sender.trim().equals(selfName.trim(), ignoreCase = true)
    }
}

/** Telefon raqamini tekshirish va tozalash (bildirishnomada raqam ko'rinsa, SMS yuborish uchun). */
object PhoneNumbers {

    private val PHONE_REGEX = Regex("^\\+?[0-9 ()\\-.]+$")

    /** Raqam bo'lsa "+998901234567" ko'rinishida, aks holda null. */
    fun normalize(raw: String?): String? {
        if (raw == null) return null
        val s = raw.trim().removePrefix("tel:").trim()
        if (s.isEmpty() || !PHONE_REGEX.matches(s)) return null
        val digits = s.filter { it.isDigit() }
        if (digits.length !in 5..15) return null
        return (if (s.startsWith("+")) "+" else "") + digits
    }
}
