package uz.jarvis.assistant

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import android.widget.Toast
import androidx.core.content.ContextCompat
import java.util.Locale

/**
 * Haydovchi rejimi. Foydalanuvchi "Telefon miyasi" ekranida o'zi yoqadi va o'zi o'chiradi.
 *
 * Har bir yangi xabar uchun suhbat:
 *   J.A.R.V.I.S: "Telegramdan xabar keldi. Yuboruvchi: Xotiningiz. Javob beraymi?"
 *   Haydovchi:   "ha"  ->  "Javobingizni ayting."  ->  (javob matni)
 *   J.A.R.V.I.S: "Siz aytdingiz: ... Yuboraymi?"  ->  "ha"  ->  yuboriladi.
 * "yo'q" desa bekor qilinadi, "o'qib ber" desa xabar matni o'qiladi.
 * Javob HECH QACHON haydovchi ovozda "ha" deb tasdiqlamaguncha yuborilmaydi.
 *
 * Mikrofon va ovoz faqat shu rejim yoqilgan paytda ishlaydi; doimiy bildirishnoma buni ko'rsatib turadi.
 */
class DriverModeService : Service() {

    private val handler = Handler(Looper.getMainLooper())
    private val queue = ArrayDeque<IncomingMessage>()
    private var busy = false
    private var stopped = false
    private var started = false

    // ---- ovoz chiqarish (TTS) ----
    private var tts: TextToSpeech? = null
    private var ttsReady = false
    private var pendingFirstSpeech: Pair<String, () -> Unit>? = null
    private var utteranceCounter = 0
    private var activeUtterance: String? = null
    private var afterSpeech: (() -> Unit)? = null
    private var speechWatchdog: Runnable? = null

    // ---- ovozni tanib olish ----
    private var recognizer: SpeechRecognizer? = null
    private var listenWatchdog: Runnable? = null

    // ---- audio fokus ----
    private var focusRequest: AudioFocusRequest? = null

    private val pumpRunnable = Runnable { pump() }

    companion object {
        const val ACTION_STOP = "uz.jarvis.assistant.action.STOP_DRIVER_MODE"

        /** Qurilmadagi (jarayon ichidagi) ishlayotgan nusxa. null = haydovchi rejimi o'chiq. */
        @Volatile
        var instance: DriverModeService? = null
            private set

        fun isRunning(): Boolean = instance != null

        fun start(context: Context) {
            ContextCompat.startForegroundService(context, Intent(context, DriverModeService::class.java))
        }

        fun stop(context: Context) {
            context.stopService(Intent(context, DriverModeService::class.java))
        }

        private const val CHANNEL_ID = "jarvis_driver_mode"
        private const val NOTIFICATION_ID = 2001

        /** ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE qiymati (API 30+), kompilyatsiya versiyasiga bog'liq bo'lmasligi uchun. */
        private const val FGS_TYPE_MICROPHONE = 128

        private const val MAX_QUEUE = 10
        private const val MESSAGE_TTL_MS = 10 * 60 * 1000L
        private const val CALL_RETRY_MS = 8_000L
        private const val NEXT_MESSAGE_GAP_MS = 1_000L
        private const val LISTEN_TIMEOUT_MS = 12_000L
        private const val MAX_RETRIES = 1
    }

    // ---- hayot sikli ------------------------------------------------------------------------------

    override fun onCreate() {
        super.onCreate()
        instance = this
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            stopSelf()
            return START_NOT_STICKY
        }
        if (!started) {
            if (!enterForeground()) {
                Toast.makeText(
                    this,
                    "Haydovchi rejimini yoqib bo'lmadi. Mikrofon ruxsatini tekshiring.",
                    Toast.LENGTH_LONG
                ).show()
                stopSelf()
                return START_NOT_STICKY
            }
            started = true
            initTts()
        }
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        stopped = true
        handler.removeCallbacksAndMessages(null)
        stopRecognizer()
        queue.clear()
        tts?.let {
            try {
                it.stop()
                it.shutdown()
            } catch (e: Exception) {
                // allaqachon to'xtagan
            }
        }
        tts = null
        abandonFocus()
        if (instance === this) instance = null
        super.onDestroy()
    }

    // ---- tashqaridan chaqiriladi (asosiy oqimdan) ----------------------------------------------

    fun enqueue(message: IncomingMessage) {
        handler.post {
            if (stopped) return@post
            while (queue.size >= MAX_QUEUE) queue.removeFirst()
            queue.addLast(message)
            pump()
        }
    }

    /** Foydalanuvchi xabarni boshqa joyda ko'rib bo'lgan: navbatda turganini e'lon qilmaymiz. */
    fun onNotificationRemoved(key: String) {
        handler.post { queue.removeAll { it.key == key } }
    }

    // ---- navbat ---------------------------------------------------------------------------------------

    private fun pump() {
        if (stopped || busy || !ttsReady) return

        var next: IncomingMessage? = null
        while (next == null) {
            val candidate = queue.removeFirstOrNull() ?: return
            if (System.currentTimeMillis() - candidate.postedAt <= MESSAGE_TTL_MS) next = candidate
        }

        if (isInCall()) {
            // Qo'ng'iroq paytida gapirmaymiz: xabar navbat boshida qoladi, keyinroq qayta urinamiz.
            queue.addFirst(next)
            handler.removeCallbacks(pumpRunnable)
            handler.postDelayed(pumpRunnable, CALL_RETRY_MS)
            return
        }

        busy = true
        requestFocus()
        begin(next)
    }

    private fun finishCurrent() {
        stopRecognizer()
        busy = false
        abandonFocus()
        handler.postDelayed({ pump() }, NEXT_MESSAGE_GAP_MS)
    }

    private fun isInCall(): Boolean {
        val audio = getSystemService(Context.AUDIO_SERVICE) as? AudioManager ?: return false
        val mode = audio.mode
        return mode == AudioManager.MODE_IN_CALL ||
            mode == AudioManager.MODE_IN_COMMUNICATION ||
            mode == AudioManager.MODE_RINGTONE
    }

    // ---- suhbat ssenariysi ------------------------------------------------------------------------

    private fun begin(message: IncomingMessage) {
        val intro = SpokenText.announcement(
            message.spokenAppName, message.sender, message.groupTitle, message.canReply
        )
        if (!message.canReply) {
            speak(intro) { finishCurrent() }
            return
        }
        // Intro "Javob beraymi?" bilan tugaydi: darrov javobni tinglaymiz.
        speak(intro) { offer(message, null) }
    }

    private fun offer(message: IncomingMessage, prompt: String?) {
        askChoice(prompt, 0) { command ->
            when (command) {
                VoiceCommand.SpokenText.YES -> dictate(message, 0)
                VoiceCommand.SpokenText.READ -> speak(SpokenText.messageBody(message.text)) {
                    offer(message, SpokenText.ASK_REPLY)
                }
                else -> speak(SpokenText.OK) { finishCurrent() }
            }
        }
    }

    private fun dictate(message: IncomingMessage, attempt: Int) {
        speak(SpokenText.ASK_DICTATION) {
            listen(
                onHeard = { phrases ->
                    val text = phrases.first().trim()
                    if (VoiceCommands.isCancelPhrase(text)) {
                        speak(SpokenText.CANCELLED) { finishCurrent() }
                    } else {
                        confirm(message, text.take(ReplySender.MAX_REPLY_CHARS))
                    }
                },
                onFail = { canRetry ->
                    if (canRetry && attempt < MAX_RETRIES) {
                        speak(SpokenText.DID_NOT_HEAR) { dictate(message, attempt + 1) }
                    } else if (canRetry) {
                        giveUp(SpokenText.NO_ANSWER)
                    } else {
                        giveUp(SpokenText.RECOGNIZER_UNAVAILABLE)
                    }
                }
            )
        }
    }

    private fun confirm(message: IncomingMessage, text: String) {
        askChoice(SpokenText.confirmReply(text), 0) { command ->
            when (command) {
                VoiceCommand.SpokenText.YES -> sendReply(message, text)
                VoiceCommand.SpokenText.RETRY -> dictate(message, 0)
                else -> speak(SpokenText.CANCELLED) { finishCurrent() }
            }
        }
    }

    private fun sendReply(message: IncomingMessage, text: String) {
        val say = when (val result = ReplySender.send(this, message, text)) {
            is ReplyResult.Sent -> SpokenText.SENT
            is ReplyResult.NoChannel -> SpokenText.NO_CHANNEL
            is ReplyResult.PermissionMissing -> SpokenText.NO_SMS_PERMISSION
            is ReplyResult.Failed -> {
                result.reason.length // sabab faqat ichki: haydovchiga qisqa gap aytiladi
                SpokenText.SEND_FAILED
            }
        }
        speak(say) { finishCurrent() }
    }

    /** prompt != null bo'lsa avval o'shani aytadi, keyin "ha / yo'q / o'qib ber" javobini tinglaydi. */
    private fun askChoice(prompt: String?, attempt: Int, onCommand: (VoiceCommand) -> Unit) {
        val listenNow = {
            listen(
                onHeard = { phrases ->
                    val command = VoiceCommands.parseAny(phrases)
                    if (command == VoiceCommand.UNKNOWN) retryChoice(attempt, onCommand) else onCommand(command)
                },
                onFail = { canRetry ->
                    if (canRetry) retryChoice(attempt, onCommand) else giveUp(SpokenText.RECOGNIZER_UNAVAILABLE)
                }
            )
        }
        if (prompt == null) listenNow() else speak(prompt) { listenNow() }
    }

    private fun retryChoice(attempt: Int, onCommand: (VoiceCommand) -> Unit) {
        if (attempt >= MAX_RETRIES) {
            giveUp(SpokenText.NO_ANSWER)
        } else {
            askChoice(SpokenText.DID_NOT_UNDERSTAND, attempt + 1, onCommand)
        }
    }

    private fun giveUp(text: String) {
        speak(text) { finishCurrent() }
    }

    // ---- ovoz chiqarish ---------------------------------------------------------------------------

    private fun initTts() {
        tts = TextToSpeech(applicationContext) { status ->
            handler.post {
                val engine = tts
                if (stopped || engine == null) return@post
                if (status != TextToSpeech.SUCCESS || !configureLanguage(engine)) {
                    Toast.makeText(
                        this,
                        "Ovoz dvigateli (TTS) ishga tushmadi. Telefon sozlamalarida Text-to-speech'ni tekshiring.",
                        Toast.LENGTH_LONG
                    ).show()
                    stopSelf()
                    return@post
                }
                engine.setAudioAttributes(
                    AudioAttributes.Builder()
                        .setUsage(AudioAttributes.USAGE_ASSISTANCE_NAVIGATION_GUIDANCE)
                        .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                        .build()
                )
                engine.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
                    override fun onStart(utteranceId: String?) {}

                    override fun onDone(utteranceId: String?) {
                        handler.post { completeSpeech(utteranceId) }
                    }

                    @Suppress("OVERRIDE_DEPRECATION", "DEPRECATION")
                    override fun onError(utteranceId: String?) {
                        handler.post { completeSpeech(utteranceId) }
                    }

                    override fun onError(utteranceId: String?, errorCode: Int) {
                        handler.post { completeSpeech(utteranceId) }
                    }
                })
                ttsReady = true
                pendingFirstSpeech?.let {
                    pendingFirstSpeech = null
                    speak(it.first, it.second)
                }
                pump()
            }
        }
    }

    /** Tanlangan til bo'lmasa rus, keyin ingliz tiliga o'tadi (o'zbek ovozi hamma telefonda yo'q). */
    private fun configureLanguage(engine: TextToSpeech): Boolean {
        val wanted = Locale.forLanguageTag(VoiceSettings.language(this))
        val order = listOf(wanted, Locale.forLanguageTag("ru-RU"), Locale.ENGLISH)
        for (locale in order) {
            val result = engine.setLanguage(locale)
            if (result != TextToSpeech.LANG_MISSING_DATA && result != TextToSpeech.LANG_NOT_SUPPORTED) return true
        }
        return false
    }

    private fun speak(text: String, then: () -> Unit) {
        val engine = tts
        if (engine == null || !ttsReady) {
            pendingFirstSpeech = text to then
            return
        }
        val id = "jarvis_" + (++utteranceCounter)
        activeUtterance = id
        afterSpeech = then

        val result = engine.speak(text, TextToSpeech.QUEUE_FLUSH, null, id)
        if (result == TextToSpeech.ERROR) {
            completeSpeech(id)
            return
        }
        // TTS hech qachon "tugadi" demasa, suhbat qotib qolmasligi uchun.
        val watchdog = Runnable { completeSpeech(id) }
        speechWatchdog = watchdog
        handler.postDelayed(watchdog, 6_000L + text.length * 90L)
    }

    private fun completeSpeech(utteranceId: String?) {
        if (utteranceId == null || utteranceId != activeUtterance) return
        activeUtterance = null
        speechWatchdog?.let { handler.removeCallbacks(it) }
        speechWatchdog = null
        val next = afterSpeech
        afterSpeech = null
        next?.invoke()
    }

    // ---- ovozni tanib olish ------------------------------------------------------------------------

    /**
     * Bir marta tinglaydi. onFail(canRetry): canRetry=false bo'lsa tanib olish umuman mavjud emas.
     */
    private fun listen(onHeard: (List<String>) -> Unit, onFail: (Boolean) -> Unit) {
        stopRecognizer()
        if (!SpeechRecognizer.isRecognitionAvailable(this) ||
            !PermissionHelper.isGranted(this, Manifest.permission.RECORD_AUDIO)
        ) {
            onFail(false)
            return
        }

        val rec = SpeechRecognizer.createSpeechRecognizer(this)
        recognizer = rec
        var finished = false

        fun finish(block: () -> Unit) {
            if (finished) return
            finished = true
            listenWatchdog?.let { handler.removeCallbacks(it) }
            listenWatchdog = null
            handler.post {
                try {
                    rec.cancel()
                    rec.destroy()
                } catch (e: Exception) {
                    // allaqachon yopilgan
                }
                if (recognizer === rec) recognizer = null
                if (!stopped) block()
            }
        }

        rec.setRecognitionListener(object : RecognitionListener {
            override fun onReadyForSpeech(params: Bundle?) {}
            override fun onBeginningOfSpeech() {}
            override fun onRmsChanged(rmsdB: Float) {}
            override fun onBufferReceived(buffer: ByteArray?) {}
            override fun onEndOfSpeech() {}
            override fun onPartialResults(partialResults: Bundle?) {}
            override fun onEvent(eventType: Int, params: Bundle?) {}

            override fun onError(error: Int) {
                finish { onFail(true) }
            }

            override fun onResults(results: Bundle?) {
                val phrases = results?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
                    .orEmpty().filter { it.isNotBlank() }
                finish { if (phrases.isEmpty()) onFail(true) else onHeard(phrases) }
            }
        })

        val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
            putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            putExtra(RecognizerIntent.EXTRA_LANGUAGE, VoiceSettings.language(this@DriverModeService))
            putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 3)
            putExtra(RecognizerIntent.EXTRA_CALLING_PACKAGE, packageName)
        }

        val watchdog = Runnable { finish { onFail(true) } }
        listenWatchdog = watchdog
        handler.postDelayed(watchdog, LISTEN_TIMEOUT_MS)

        try {
            rec.startListening(intent)
        } catch (e: Exception) {
            finish { onFail(true) }
        }
    }

    private fun stopRecognizer() {
        listenWatchdog?.let { handler.removeCallbacks(it) }
        listenWatchdog = null
        val rec = recognizer
        recognizer = null
        if (rec != null) {
            try {
                rec.cancel()
                rec.destroy()
            } catch (e: Exception) {
                // allaqachon yopilgan
            }
        }
    }

    // ---- audio fokus ----------------------------------------------------------------------------------

    @Suppress("DEPRECATION")
    private fun requestFocus() {
        val audio = getSystemService(Context.AUDIO_SERVICE) as? AudioManager ?: return
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val request = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK)
                .setAudioAttributes(
                    AudioAttributes.Builder()
                        .setUsage(AudioAttributes.USAGE_ASSISTANCE_NAVIGATION_GUIDANCE)
                        .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                        .build()
                )
                .build()
            focusRequest = request
            audio.requestAudioFocus(request)
        } else {
            audio.requestAudioFocus(null, AudioManager.STREAM_MUSIC, AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK)
        }
    }

    @Suppress("DEPRECATION")
    private fun abandonFocus() {
        val audio = getSystemService(Context.AUDIO_SERVICE) as? AudioManager ?: return
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            focusRequest?.let { audio.abandonAudioFocusRequest(it) }
            focusRequest = null
        } else {
            audio.abandonAudioFocus(null)
        }
    }

    // ---- doimiy bildirishnoma ----------------------------------------------------------------------

    private fun enterForeground(): Boolean {
        return try {
            createChannel()
            val notification = buildNotification()
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                startForeground(NOTIFICATION_ID, notification, FGS_TYPE_MICROPHONE)
            } else {
                startForeground(NOTIFICATION_ID, notification)
            }
            true
        } catch (e: Exception) {
            false
        }
    }

    private fun createChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val manager = getSystemService(NotificationManager::class.java) ?: return
        manager.createNotificationChannel(
            NotificationChannel(CHANNEL_ID, "Haydovchi rejimi", NotificationManager.IMPORTANCE_LOW)
        )
    }

    @Suppress("DEPRECATION")
    private fun buildNotification(): Notification {
        val immutable = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) PendingIntent.FLAG_IMMUTABLE else 0
        val stopIntent = PendingIntent.getService(
            this, 0,
            Intent(this, DriverModeService::class.java).setAction(ACTION_STOP),
            PendingIntent.FLAG_UPDATE_CURRENT or immutable
        )
        val openIntent = PendingIntent.getActivity(
            this, 1,
            Intent(this, PhoneBrainActivity::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or immutable
        )
        val builder = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            Notification.Builder(this, CHANNEL_ID)
        } else {
            Notification.Builder(this)
        }
        return builder
            .setSmallIcon(android.R.drawable.ic_btn_speak_now)
            .setContentTitle("J.A.R.V.I.S haydovchi rejimi yoqilgan")
            .setContentText("Yangi xabarlar ovozda yetkaziladi. To'xtatish uchun bosing.")
            .setOngoing(true)
            .setContentIntent(openIntent)
            .addAction(android.R.drawable.ic_menu_close_clear_cancel, "To'xtatish", stopIntent)
            .build()
    }
}
