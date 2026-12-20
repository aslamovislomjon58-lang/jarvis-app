package uz.jarvis.assistant

import java.util.Locale

/** Ilova tillari. [tag] TTS/ovoz tanish uchun, [code] esa VoiceChooser bilan mos til kodi. */
enum class AppLanguage(val tag: String, val code: String) {
    UZBEK("uz-UZ", "uz"),
    ENGLISH("en-US", "en"),
    RUSSIAN("ru-RU", "ru"),
    TURKISH("tr-TR", "tr");

    companion object {
        /** "uz", "uz-UZ", "ru_RU" kabi qiymatdan til topadi; noma'lum bo'lsa O'zbekcha. */
        fun fromTag(tag: String?): AppLanguage {
            val code = tag?.trim()?.substringBefore('-')?.substringBefore('_')?.lowercase(Locale.ROOT)
            return values().firstOrNull { it.code == code } ?: UZBEK
        }
    }
}

/** Hozir qaysi savolga javob kutilayotgani. Faqat shu holatga tegishli buyruqlar tan olinadi. */
enum class VoiceContext { INCOMING_CALL, CONFIRMATION, MESSAGE }

enum class VoiceCommand {
    ACCEPT_CALL, REJECT_CALL,
    CONFIRM, CANCEL,
    READ, REPLY, SKIP, REPEAT, STOP
}

/**
 * Tanib olingan matnni buyruqqa aylantiradi (Android'ga bog'liq emas, shuning uchun sinab ko'rish oson).
 *
 * Xato-xavfsizlik qoidalari (haydovchi xavfsizligi uchun):
 *  - Faqat joriy [VoiceContext] ga tegishli buyruqlar qidiriladi.
 *  - Gap 6 so'zdan uzun bo'lsa (shovqin / suhbat) buyruq hisoblanmaydi.
 *  - "Xavfsiz" buyruqlar (CANCEL, STOP, SKIP) har doim "harakat" buyruqlaridan ustun turadi.
 *  - Inkor bo'lsa ("qabul qilma", "don't send", "РЅРµ РїСЂРёРЅРёРјР°Р№", "gГ¶nderme") harakat buyrug'i bajarilmaydi.
 *  - Ikki xil harakat buyrug'iga teng mos kelsa (noaniqlik) hech narsa bajarilmaydi (null).
 */
object VoiceCommands {

    private const val MAX_WORDS = 6

    private val CONTEXT_COMMANDS: Map<VoiceContext, List<VoiceCommand>> = mapOf(
        VoiceContext.INCOMING_CALL to listOf(VoiceCommand.ACCEPT_CALL, VoiceCommand.REJECT_CALL),
        VoiceContext.CONFIRMATION to listOf(VoiceCommand.CONFIRM, VoiceCommand.CANCEL),
        VoiceContext.MESSAGE to listOf(
            VoiceCommand.READ, VoiceCommand.REPLY, VoiceCommand.SKIP, VoiceCommand.REPEAT, VoiceCommand.STOP
        )
    )

    /** Ustuvorlik tartibi: xavfsiz buyruqlar birinchi. */
    private val SAFE_ORDER = listOf(VoiceCommand.CANCEL, VoiceCommand.STOP, VoiceCommand.SKIP)

    private fun p(vararg phrases: String): List<List<String>> = phrases.map { tokenize(it) }

    private val PHRASES: Map<AppLanguage, Map<VoiceCommand, List<List<String>>>> = mapOf(
        AppLanguage.UZBEK to mapOf(
            VoiceCommand.ACCEPT_CALL to p("qabul qil", "qabul qilish", "javob ber", "ko'tar", "trubkani ko'tar", "qo'ng'iroqni qabul qil"),
            VoiceCommand.REJECT_CALL to p("rad et", "rad qil", "rad etish", "qo'ng'iroqni rad et", "trubkani qo'y"),
            VoiceCommand.CONFIRM to p("ha", "tasdiqla", "tasdiqlayman", "tasdiqlash", "yubor", "jo'nat", "xo'p", "mayli", "ok", "okay"),
            VoiceCommand.CANCEL to p("yo'q", "bekor", "bekor qil", "yuborma", "yo'q yuborma", "kerak emas", "to'xta"),
            VoiceCommand.READ to p("o'qi", "o'qib ber", "o'qib bering", "xabarni o'qi", "ayt"),
            VoiceCommand.REPLY to p("javob yoz", "javob yozing", "javob qaytar", "javob yubor"),
            VoiceCommand.SKIP to p("keyingisi", "keyingi", "o'tkazib yubor", "o'tkaz"),
            VoiceCommand.REPEAT to p("takrorla", "qayta o'qi", "yana o'qi", "yana"),
            VoiceCommand.STOP to p("to'xta", "jim", "bas", "yetarli")
        ),
        AppLanguage.ENGLISH to mapOf(
            VoiceCommand.ACCEPT_CALL to p("answer", "accept", "pick up", "answer the call", "accept the call", "answer call", "accept call"),
            VoiceCommand.REJECT_CALL to p("reject", "decline", "hang up", "reject the call", "decline the call", "reject call", "decline call"),
            VoiceCommand.CONFIRM to p("yes", "yeah", "confirm", "send", "send it", "go ahead", "do it", "ok", "okay"),
            VoiceCommand.CANCEL to p("no", "cancel", "don't send", "do not send", "never mind", "nevermind", "abort"),
            VoiceCommand.READ to p("read", "read it", "read message", "read the message", "read it out"),
            VoiceCommand.REPLY to p("reply", "respond", "write back", "send reply", "reply to it"),
            VoiceCommand.SKIP to p("skip", "next", "next message", "ignore"),
            VoiceCommand.REPEAT to p("repeat", "again", "say again", "read again", "once more"),
            VoiceCommand.STOP to p("stop", "quiet", "enough", "be quiet")
        ),
        AppLanguage.RUSSIAN to mapOf(
            VoiceCommand.ACCEPT_CALL to p("РїСЂРёРјРё", "РїСЂРёРЅСЏС‚СЊ", "РїСЂРёРЅРёРјР°Р№", "РѕС‚РІРµС‚СЊ", "РѕС‚РІРµС‚РёС‚СЊ", "РІРѕР·СЊРјРё С‚СЂСѓР±РєСѓ", "РїРѕРґРЅРёРјРё С‚СЂСѓР±РєСѓ", "РїСЂРёРјРё Р·РІРѕРЅРѕРє", "РѕС‚РІРµС‚СЊ РЅР° Р·РІРѕРЅРѕРє"),
            VoiceCommand.REJECT_CALL to p("РѕС‚РєР»РѕРЅРё", "РѕС‚РєР»РѕРЅРёС‚СЊ", "СЃР±СЂРѕСЃСЊ", "СЃР±СЂРѕСЃРёС‚СЊ", "РѕС‚Р±РѕР№", "РїРѕР»РѕР¶Рё С‚СЂСѓР±РєСѓ", "РѕС‚РєР»РѕРЅРё Р·РІРѕРЅРѕРє", "СЃР±СЂРѕСЃСЊ Р·РІРѕРЅРѕРє"),
            VoiceCommand.CONFIRM to p("РґР°", "РїРѕРґС‚РІРµСЂР¶РґР°СЋ", "РїРѕРґС‚РІРµСЂРґРё", "РѕС‚РїСЂР°РІСЊ", "РѕС‚РїСЂР°РІРёС‚СЊ", "РґР°РІР°Р№", "РєРѕРЅРµС‡РЅРѕ", "С…РѕСЂРѕС€Рѕ", "РѕРє", "РѕРєРµР№"),
            VoiceCommand.CANCEL to p("РЅРµС‚", "РѕС‚РјРµРЅР°", "РѕС‚РјРµРЅРё", "РЅРµ РѕС‚РїСЂР°РІР»СЏР№", "РЅРµ РЅР°РґРѕ", "С…РІР°С‚РёС‚"),
            VoiceCommand.READ to p("РїСЂРѕС‡РёС‚Р°Р№", "РїСЂРѕС‡С‚Рё", "С‡РёС‚Р°Р№", "РїСЂРѕС‡РёС‚Р°С‚СЊ", "Р·Р°С‡РёС‚Р°Р№", "РїСЂРѕС‡РёС‚Р°Р№ СЃРѕРѕР±С‰РµРЅРёРµ"),
            VoiceCommand.REPLY to p("РѕС‚РІРµС‚СЊ", "РѕС‚РІРµС‚РёС‚СЊ", "РЅР°РїРёС€Рё РѕС‚РІРµС‚", "РЅР°РїРёС€Рё", "РѕС‚РІРµС‚"),
            VoiceCommand.SKIP to p("РїСЂРѕРїСѓСЃС‚Рё", "РїСЂРѕРїСѓСЃС‚РёС‚СЊ", "СЃР»РµРґСѓСЋС‰РµРµ", "СЃР»РµРґСѓСЋС‰РёР№", "РґР°Р»СЊС€Рµ", "РёРіРЅРѕСЂРёСЂСѓР№"),
            VoiceCommand.REPEAT to p("РїРѕРІС‚РѕСЂРё", "РїРѕРІС‚РѕСЂРёС‚СЊ", "РµС‰С‘ СЂР°Р·", "СЃРЅРѕРІР°"),
            VoiceCommand.STOP to p("СЃС‚РѕРї", "С…РІР°С‚РёС‚", "С‚РёС…Рѕ", "Р·Р°РјРѕР»С‡Рё", "РґРѕСЃС‚Р°С‚РѕС‡РЅРѕ", "РѕСЃС‚Р°РЅРѕРІРёСЃСЊ")
        ),
        AppLanguage.TURKISH to mapOf(
            VoiceCommand.ACCEPT_CALL to p("kabul et", "cevapla", "aГ§", "telefonu aГ§", "aramayД± kabul et", "aramayД± cevapla", "Г§aДџrД±yД± kabul et"),
            VoiceCommand.REJECT_CALL to p("reddet", "aramayД± reddet", "Г§aДџrД±yД± reddet", "kapat", "telefonu kapat"),
            VoiceCommand.CONFIRM to p("evet", "onayla", "onaylД±yorum", "gГ¶nder", "tamam", "olur", "peki"),
            VoiceCommand.CANCEL to p("hayД±r", "iptal", "iptal et", "gГ¶nderme", "vazgeГ§", "yok"),
            VoiceCommand.READ to p("oku", "mesajД± oku", "oku bakalД±m"),
            VoiceCommand.REPLY to p("cevap yaz", "yanД±t yaz", "cevap ver", "yanД±tla"),
            VoiceCommand.SKIP to p("geГ§", "sonraki", "sД±radaki", "atla", "sonrakine geГ§"),
            VoiceCommand.REPEAT to p("tekrar", "tekrarla", "tekrar oku", "bir daha"),
            VoiceCommand.STOP to p("dur", "yeter", "sus", "kes", "bitir")
        )
    )

    /** Inkor so'zlari: harakat buyrug'i bilan birga kelsa buyruq bekor qilinadi. */
    private val NEGATORS: Map<AppLanguage, Set<String>> = mapOf(
        AppLanguage.UZBEK to setOf("emas", "yo'q", "yoq", "yuborma", "yubormang", "qilma", "qilmang", "olma", "etma", "ko'tarma", "yozma", "o'qima")
            .map { normalize(it) }.toSet(),
        AppLanguage.ENGLISH to setOf("no", "not", "don't", "dont", "never")
            .map { normalize(it) }.toSet(),
        AppLanguage.RUSSIAN to setOf("РЅРµ", "РЅРµС‚", "РЅРё")
            .map { normalize(it) }.toSet(),
        AppLanguage.TURKISH to setOf("deДџil", "hayД±r", "yok", "etme", "gГ¶nderme", "aГ§ma", "reddetme", "cevaplama", "okuma")
            .map { normalize(it) }.toSet()
    )

    /**
     * @return aniq buyruq, yoki tushunilmasa / noaniq bo'lsa / xavfli bo'lsa null.
     */
    fun parse(raw: String?, language: AppLanguage, context: VoiceContext): VoiceCommand? {
        if (raw.isNullOrBlank()) return null
        val tokens = tokenize(raw)
        if (tokens.isEmpty() || tokens.size > MAX_WORDS) return null

        val table = PHRASES.getValue(language)
        val hits = LinkedHashMap<VoiceCommand, Int>()
        for (command in CONTEXT_COMMANDS.getValue(context)) {
            val best = table[command].orEmpty()
                .filter { containsSequence(tokens, it) }
                .maxOfOrNull { it.size } ?: continue
            hits[command] = best
        }
        if (hits.isEmpty()) return null

        for (safe in SAFE_ORDER) if (safe in hits) return safe

        if (tokens.any { it in NEGATORS.getValue(language) }) return null
        val top = hits.values.maxOrNull() ?: return null
        return hits.filterValues { it == top }.keys.singleOrNull()
    }

    // ---- matn normallashtirish ---------------------------------------------------------------

    /** Kichik harf, turli apostroflar -> ', turkcha/ruscha harflarni soddalashtirish, tinish belgilarsiz. */
    internal fun normalize(raw: String): String = tokenize(raw).joinToString(" ")

    internal fun tokenize(raw: String): List<String> {
        val sb = StringBuilder(raw.length)
        for (original in raw.lowercase(Locale.ROOT)) {
            val ch = when (original) {
                '\u02BB', '\u02BC', '\u2018', '\u2019', '\u0060', '\u00B4', '\u2032' -> '\''
                'Д±' -> 'i'
                'Еџ' -> 's'
                'Г§' -> 'c'
                'Дџ' -> 'g'
                'Г¶' -> 'o'
                'Гј' -> 'u'
                'Гў' -> 'a'
                'Г®' -> 'i'
                'Г»' -> 'u'
                'С‘' -> 'Рµ' // ruscha yo -> ye (ikkalasi ham kirill)
                else -> original
            }
            when {
                ch == '\u0307' -> Unit // "Д°" kichik harfga o'tganda qoladigan nuqta
                ch.isLetterOrDigit() || ch == '\'' -> sb.append(ch)
                else -> sb.append(' ')
            }
        }
        return sb.toString()
            .split(' ')
            .map { it.trim('\'') }
            .filter { it.isNotEmpty() }
    }

    private fun containsSequence(tokens: List<String>, phrase: List<String>): Boolean {
        if (phrase.isEmpty() || phrase.size > tokens.size) return false
        for (start in 0..tokens.size - phrase.size) {
            var match = true
            for (offset in phrase.indices) {
                if (tokens[start + offset] != phrase[offset]) {
                    match = false
                    break
                }
            }
            if (match) return true
        }
        return false
    }
}


fun VoiceCommands.parseAny(phrases: List<String>?): VoiceCommand {
    if (phrases.isNullOrEmpty()) return VoiceCommand.UNKNOWN
    for (p in phrases) {
        val cmd = parse(p)
        if (cmd != VoiceCommand.UNKNOWN) return cmd
    }
    return VoiceCommand.UNKNOWN
}
