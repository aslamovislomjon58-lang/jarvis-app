package uz.jarvis.assistant

import android.content.Context
import android.media.AudioAttributes
import android.os.Handler
import android.os.Looper
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import android.speech.tts.Voice
import java.util.Locale
import java.util.concurrent.ConcurrentHashMap

/**
 * TextToSpeech o'rami. Tilga mos ovozni [VoiceChooser] orqali tanlaydi (ayol ovozi afzal),
 * ovoz topilmasa dvigatelning standart ovoziga o'tadi.
 *
 * Qoidalar:
 *  - Asosiy (UI) oqimda yarating va chaqiring; `onDone` qaytarmalari ham asosiy oqimda keladi.
 *  - `speak(..., onDone)`: gap tugasa yoki xato bo'lsa `onDone` chaqiriladi (oqim qotib qolmasligi uchun).
 *    Yangi gap bilan to'xtatilgan (flush) gapning `onDone` si chaqirilmaydi.
 *  - Dvigatel tayyor bo'lguncha berilgan gaplar navbatda turadi.
 */
class SpeechOut(
    context: Context,
    language: AppLanguage = AppLanguage.UZBEK,
    preferFemale: Boolean = true,
    /** Dvigatel tayyor bo'lganda (va til almashtirilganda) natija bilan chaqiriladi. */
    private val onStatus: (Status) -> Unit = {}
) {
    enum class Status { READY, LANGUAGE_MISSING, ENGINE_FAILED }

    private class Queued(val text: String, val flush: Boolean, val onDone: (() -> Unit)?)

    private val app: Context = context.applicationContext
    private val main = Handler(Looper.getMainLooper())
    private val callbacks = ConcurrentHashMap<String, () -> Unit>()
    private val waiting = mutableListOf<Queued>()

    private var engine: TextToSpeech? = null
    private var language: AppLanguage = language
    private var preferFemale: Boolean = preferFemale
    private var ready = false
    private var failed = false
    private var counter = 0L

    val isReady: Boolean get() = ready

    val isSpeaking: Boolean get() = try {
        engine?.isSpeaking == true
    } catch (e: Exception) {
        false
    }

    init {
        engine = TextToSpeech(app) { status -> main.post { onEngineInit(status) } }
    }

    private fun onEngineInit(status: Int) {
        val tts = engine ?: return
        if (status != TextToSpeech.SUCCESS) {
            engine = null
            failWaiting()
            onStatus(Status.ENGINE_FAILED)
            return
        }
        tts.setAudioAttributes(
            AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_ASSISTANT)
                .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                .build()
        )
        tts.setOnUtteranceProgressListener(progressListener)
        ready = true
        val result = applyVoice()
        onStatus(result)
        val queued = waiting.toList()
        waiting.clear()
        for (item in queued) speak(item.text, item.flush, item.onDone)
    }

    /** Tilni (va ayol ovozi afzalligini) almashtiradi. */
    fun setLanguage(newLanguage: AppLanguage, newPreferFemale: Boolean = preferFemale): Status {
        language = newLanguage
        preferFemale = newPreferFemale
        if (failed) return Status.ENGINE_FAILED
        if (!ready) return Status.READY // dvigatel tayyor bo'lganda yangi til qo'llanadi
        val result = applyVoice()
        onStatus(result)
        return result
    }

    fun speak(text: String, flush: Boolean = false, onDone: (() -> Unit)? = null) {
        if (text.isBlank() || failed) {
            onDone?.let { main.post(it) }
            return
        }
        val tts = engine
        if (!ready || tts == null) {
            if (waiting.size < MAX_WAITING) waiting.add(Queued(text, flush, onDone))
            else onDone?.let { main.post(it) }
            return
        }
        counter += 1
        val id = "jarvis-$counter"
        if (flush) callbacks.clear()
        if (onDone != null) callbacks[id] = onDone
        val mode = if (flush) TextToSpeech.QUEUE_FLUSH else TextToSpeech.QUEUE_ADD
        val result = try {
            tts.speak(text, mode, null, id)
        } catch (e: Exception) {
            TextToSpeech.ERROR
        }
        if (result != TextToSpeech.SUCCESS) {
            callbacks.remove(id)
            onDone?.let { main.post(it) }
        }
    }

    /** Hozirgi gapni to'xtatadi; kutayotgan qaytarmalar chaqirilmaydi. */
    fun stop() {
        callbacks.clear()
        try {
            engine?.stop()
        } catch (e: Exception) {
            // dvigatel allaqachon to'xtagan
        }
    }

    fun shutdown() {
        stop()
        waiting.clear()
        try {
            engine?.shutdown()
        } catch (e: Exception) {
            // e'tiborsiz
        }
        engine = null
        ready = false
        failed = true
    }

    // ---- ovoz tanlash -------------------------------------------------------------------------------

    private fun applyVoice(): Status {
        val tts = engine ?: return Status.ENGINE_FAILED
        val available: List<Voice> = try {
            tts.voices?.toList().orEmpty()
        } catch (e: Exception) {
            emptyList()
        }
        val chosenName = VoiceChooser.pick(available.map { it.toInfo() }, language.tag, preferFemale)
        val chosen = available.firstOrNull { it.name == chosenName }
        if (chosen != null && tts.setVoice(chosen) == TextToSpeech.SUCCESS) return Status.READY

        val result = tts.setLanguage(Locale.forLanguageTag(language.tag))
        return if (result == TextToSpeech.LANG_MISSING_DATA || result == TextToSpeech.LANG_NOT_SUPPORTED) {
            Status.LANGUAGE_MISSING
        } else {
            Status.READY
        }
    }

    private fun Voice.toInfo(): VoiceInfo = VoiceInfo(
        name = name,
        language = locale.language,
        country = locale.country,
        quality = quality,
        needsNetwork = isNetworkConnectionRequired,
        features = features?.toSet() ?: emptySet()
    )

    // ---- yordamchi ---------------------------------------------------------------------------------

    private fun failWaiting() {
        failed = true
        val queued = waiting.toList()
        waiting.clear()
        for (item in queued) item.onDone?.let { main.post(it) }
    }

    private val progressListener = object : UtteranceProgressListener() {
        override fun onStart(utteranceId: String?) {}

        override fun onDone(utteranceId: String?) {
            finish(utteranceId)
        }

        @Suppress("OVERRIDE_DEPRECATION")
        override fun onError(utteranceId: String?) {
            finish(utteranceId)
        }

        override fun onError(utteranceId: String?, errorCode: Int) {
            finish(utteranceId)
        }

        override fun onStop(utteranceId: String?, interrupted: Boolean) {
            if (utteranceId != null) callbacks.remove(utteranceId)
        }

        private fun finish(utteranceId: String?) {
            val callback = utteranceId?.let { callbacks.remove(it) } ?: return
            main.post(callback)
        }
    }

    private companion object {
        const val MAX_WAITING = 8
    }
}
