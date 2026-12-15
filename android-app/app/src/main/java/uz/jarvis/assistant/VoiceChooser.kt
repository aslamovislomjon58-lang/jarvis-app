package uz.jarvis.assistant

import java.util.Locale

/** TextToSpeech.getVoices() natijasining Android'ga bog'liq bo'lmagan qisqa ko'rinishi. */
data class VoiceInfo(
    val name: String,
    val language: String,
    val country: String,
    /** android.speech.tts.Voice.QUALITY_*: 100 (juda past) ... 500 (juda yuqori). */
    val quality: Int,
    val needsNetwork: Boolean,
    val features: Set<String>
)

enum class VoiceGender { FEMALE, MALE, UNKNOWN }

/**
 * Tanlangan til uchun eng mos ovozni tanlaydi.
 *
 * Eslatma: Android ovozning jinsini rasmiy maydon sifatida bermaydi. Shuning uchun jins faqat ovoz nomi
 * ("...#female_1-local") yoki features ("gender=female") dagi belgidan taxmin qilinadi. Belgi bo'lmasa
 * ayol ovozi kafolatlanmaydi: dvigatelning standart ovozi ishlatiladi.
 */
object VoiceChooser {

    private val MALE_NAME = Regex("(^|[#_\\-. ])male($|[#_\\-. 0-9])")

    fun genderOf(voice: VoiceInfo): VoiceGender {
        val name = voice.name.lowercase(Locale.ROOT)
        val features = voice.features.map { it.lowercase(Locale.ROOT) }
        if (name.contains("female") || features.any { it.contains("female") }) return VoiceGender.FEMALE
        if (MALE_NAME.containsMatchIn(name) || features.any { it == "male" || it == "gender=male" }) return VoiceGender.MALE
        return VoiceGender.UNKNOWN
    }

    /** Mos ovozning nomini qaytaradi; til bo'yicha ovoz topilmasa null. */
    fun pick(voices: List<VoiceInfo>, languageTag: String, preferFemale: Boolean): String? {
        val wantLanguage = languageTag.substringBefore('-').lowercase(Locale.ROOT)
        val wantCountry = languageTag.substringAfter('-', "").uppercase(Locale.ROOT)

        var best: VoiceInfo? = null
        var bestScore = Int.MIN_VALUE
        for (voice in voices) {
            if (!voice.language.equals(wantLanguage, ignoreCase = true)) continue
            var score = voice.quality / 10
            if (wantCountry.isNotEmpty() && voice.country.equals(wantCountry, ignoreCase = true)) score += 40
            if (voice.needsNetwork) score -= 15 // yo'lda internet uzilishi mumkin
            if (preferFemale) {
                when (genderOf(voice)) {
                    VoiceGender.FEMALE -> score += 60
                    VoiceGender.MALE -> score -= 60
                    VoiceGender.UNKNOWN -> Unit
                }
            }
            if (score > bestScore) {
                bestScore = score
                best = voice
            }
        }
        return best?.name
    }
}
