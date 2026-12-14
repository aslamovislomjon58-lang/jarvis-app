package uz.jarvis.assistant

import android.Manifest
import android.annotation.SuppressLint
import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.net.Uri
import android.os.Bundle
import android.provider.Settings
import android.speech.RecognizerIntent
import android.text.InputType
import android.view.Menu
import android.view.MenuItem
import android.view.View
import android.view.ViewGroup
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.webkit.WebMessageCompat
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import androidx.webkit.JavaScriptReplyProxy
import kotlinx.coroutines.launch
import org.json.JSONException
import org.json.JSONObject

object Config {
    /**
     * docs/index.html joylashgan GitHub Pages manzili (oxiri "/" bilan), masalan:
     * "https://ali.github.io/jarvis-app/". Faqat shu origin'dagi sahifa telefonni boshqarish kanaliga ulanadi.
     */
    const val FRONTEND_URL = "https://aslamovislomjon58-lang.github.io/jarvis-app/"
    const val PLACEHOLDER = "FOYDALANUVCHI"

    const val BRIDGE_NAME = "JarvisAndroid"
    const val PREFS = "jarvis_prefs"
    const val KEY_SECRET = "device_secret"
}

class MainActivity : AppCompatActivity(), ActionExecutor.Listener {

    private lateinit var webView: WebView
    private lateinit var banner: TextView
    private var bannerAction: (() -> Unit)? = null

    @Volatile
    private var replyProxy: JavaScriptReplyProxy? = null
    private var pendingPlan: ApprovedPlan? = null

    private val prefs by lazy { getSharedPreferences(Config.PREFS, Context.MODE_PRIVATE) }
    private val replayStore by lazy { PrefsReplayStore(applicationContext) }
    private val allowedOrigin: String by lazy { originOf(Uri.parse(Config.FRONTEND_URL)) }
    private val frontendConfigured: Boolean get() = !Config.FRONTEND_URL.contains(Config.PLACEHOLDER)

    // ---- activity natijalari ---------------------------------------------------------------

    private val speechLauncher =
        registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { res ->
            val text = if (res.resultCode == RESULT_OK) {
                res.data?.getStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS)?.firstOrNull()
            } else null
            if (text.isNullOrBlank()) post(JSONObject().put("type", "listen_error"))
            else post(JSONObject().put("type", "transcript").put("text", text))
        }

    private val permissionLauncher =
        registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { grants ->
            val plan = pendingPlan
            pendingPlan = null
            if (plan == null) return@registerForActivityResult
            if (grants.values.all { it }) start(plan)
            else rejected("Kerakli ruxsat berilmadi (qo'ng'iroq yoki SMS). Reja bajarilmadi.")
        }

    // ---- veb-sahifa bilan xavfsiz kanal ----------------------------------------------------

    private val bridgeListener = WebViewCompat.WebMessageListener { _, message: WebMessageCompat, sourceOrigin, isMainFrame, proxy ->
        // Faqat bizning saytimizning asosiy freymidan kelgan xabarlar qabul qilinadi.
        if (!isMainFrame || originOf(sourceOrigin) != allowedOrigin) return@WebMessageListener
        replyProxy = proxy
        val data = message.data ?: return@WebMessageListener
        handleMessage(data)
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        title = "J.A.R.V.I.S"

        banner = TextView(this).apply {
            setPadding(dp(14), dp(10), dp(14), dp(10))
            setTextColor(Color.WHITE)
            setBackgroundColor(0xFFB26A00.toInt())
            textSize = 14f
            visibility = View.GONE
            setOnClickListener { bannerAction?.invoke() }
        }
        webView = WebView(this)
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            addView(banner, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
            addView(webView, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f))
        }
        setContentView(root)

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (webView.canGoBack()) webView.goBack() else {
                    isEnabled = false
                    onBackPressedDispatcher.onBackPressed()
                }
            }
        })

        if (frontendConfigured) setupWebView() else refreshBanner()
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun setupWebView() {
        webView.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            allowFileAccess = false
            allowContentAccess = false
            mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
            setSupportMultipleWindows(false)
            mediaPlaybackRequiresUserGesture = false // J.A.R.V.I.S ovozli javobi o'zi boshlanishi uchun
        }
        webView.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                val uri = request.url
                if (originOf(uri) == allowedOrigin) return false
                // Boshqa saytlar (masalan YouTube qidiruvi) tashqi brauzerda ochiladi, ilova ichida emas.
                if (uri.scheme == "https" || uri.scheme == "http") {
                    try {
                        startActivity(Intent(Intent.ACTION_VIEW, uri))
                    } catch (e: ActivityNotFoundException) {
                        // brauzer yo'q
                    }
                }
                return true
            }
        }
        if (WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)) {
            WebViewCompat.addWebMessageListener(webView, Config.BRIDGE_NAME, setOf(allowedOrigin), bridgeListener)
        } else {
            showBanner("Android System WebView eskirgan: Play Market'dan yangilang.", null)
            return
        }
        webView.loadUrl(Config.FRONTEND_URL)
    }

    override fun onResume() {
        super.onResume()
        refreshBanner()
        if (replyProxy != null) post(statusJson())
    }

    override fun onDestroy() {
        replyProxy = null
        webView.destroy()
        super.onDestroy()
    }

    // ---- sahifadan kelgan xabarlar ----------------------------------------------------------

    private fun handleMessage(raw: String) {
        val msg = try {
            JSONObject(raw)
        } catch (e: JSONException) {
            return
        }
        when (msg.optString("type")) {
            "hello" -> post(statusJson())
            "run_plan" -> {
                val envelope = msg.optJSONObject("envelope")
                if (envelope == null) rejected("Ijro sxemasi yo'q.") else runPlan(envelope.toString())
            }
            "cancel" -> JarvisRuntime.executor(this).cancel()
            "listen" -> startListening(msg.optString("lang", "uz-UZ"))
            "open_accessibility" -> openAccessibilitySettings()
        }
    }

    private fun statusJson(): JSONObject = JSONObject()
        .put("type", "hello")
        .put("native", true)
        .put("version", 1)
        .put("accessibility", JarvisAccessibilityService.isEnabled(this))
        .put("secret_set", secret().length >= ApprovedPlan.MIN_SECRET_LEN)

    private fun runPlan(envelopeJson: String) {
        val nowSec = System.currentTimeMillis() / 1000
        when (val verdict = ApprovedPlan.verify(envelopeJson, secret(), nowSec, replayStore)) {
            is Verdict.Rejected -> rejected(verdict.reason)
            is Verdict.Approved -> prepare(verdict.plan)
        }
    }

    private fun prepare(plan: ApprovedPlan) {
        val needsAccessibility = plan.steps.any { it.type in ACCESSIBILITY_STEPS }
        if (needsAccessibility && !JarvisAccessibilityService.isEnabled(this)) {
            rejected("Accessibility xizmati yoqilmagan. Menyu > Accessibility sozlamalari.")
            return
        }
        val needed = LinkedHashSet<String>()
        for (step in plan.steps) {
            if (step.type == "call") needed.add(Manifest.permission.CALL_PHONE)
            if (step.type == "send_sms") needed.add(Manifest.permission.SEND_SMS)
        }
        val missing = needed.filter {
            ContextCompat.checkSelfPermission(this, it) != PackageManager.PERMISSION_GRANTED
        }
        if (missing.isNotEmpty()) {
            pendingPlan = plan
            permissionLauncher.launch(missing.toTypedArray())
            return
        }
        start(plan)
    }

    private fun start(plan: ApprovedPlan) {
        post(JSONObject().put("type", "plan_started").put("plan_id", plan.planId).put("total", plan.steps.size))
        val executor = JarvisRuntime.executor(this)
        JarvisRuntime.scope.launch { executor.run(plan, this@MainActivity) }
    }

    private fun rejected(reason: String) {
        post(JSONObject().put("type", "plan_rejected").put("reason", reason))
    }

    private fun startListening(lang: String) {
        val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
            putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            putExtra(RecognizerIntent.EXTRA_LANGUAGE, lang)
            putExtra(RecognizerIntent.EXTRA_PROMPT, "Gapiring...")
        }
        try {
            speechLauncher.launch(intent)
        } catch (e: ActivityNotFoundException) {
            post(JSONObject().put("type", "listen_error"))
        }
    }

    // ---- ActionExecutor.Listener (fon oqimidan chaqiriladi) -------------------------------------

    override fun onStep(planId: String, index: Int, total: Int, label: String, status: String, detail: String) {
        post(
            JSONObject().put("type", "step").put("plan_id", planId).put("i", index).put("total", total)
                .put("label", label).put("status", status).put("detail", detail)
        )
    }

    override fun onFinished(planId: String, ok: Boolean, completed: Int, total: Int, message: String) {
        post(
            JSONObject().put("type", "plan_done").put("plan_id", planId).put("ok", ok)
                .put("completed", completed).put("total", total).put("message", message)
        )
    }

    private fun post(obj: JSONObject) {
        val text = obj.toString()
        runOnUiThread {
            try {
                replyProxy?.postMessage(text)
            } catch (e: Exception) {
                // sahifa yopilgan yoki qayta yuklangan
            }
        }
    }

    // ---- menyu, sozlamalar, banner ----------------------------------------------------------------

    override fun onCreateOptionsMenu(menu: Menu): Boolean {
        menu.add(0, 4, 3, "Briefing")
        menu.add(0, 1, 0, "Sozlamalar (maxfiy kalit)")
        menu.add(0, 2, 1, "Accessibility sozlamalari")
        menu.add(0, 3, 2, "Ilova ma'lumotlari")
        menu.add(0, 5, 2, "Telefon miyasi")
        return true
    }

    override fun onOptionsItemSelected(item: MenuItem): Boolean {
        if (item.title?.toString()?.contains("Briefing", ignoreCase = true) == true) {
            triggerStarkBriefing("Samarkand")
            return true
        }
        when (item.itemId) {
            1 -> showSecretDialog()
            2 -> openAccessibilitySettings()
            3 -> startActivity(
                Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", packageName, null))
            )
            5 -> startActivity(Intent(this, PhoneBrainActivity::class.java))
            else -> return super.onOptionsItemSelected(item)
        }
        return true
    }

    private fun showSecretDialog() {
        val input = EditText(this).apply {
            hint = "JARVIS_DEVICE_SECRET"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
            setText(secret())
        }
        AlertDialog.Builder(this)
            .setTitle("Maxfiy kalit")
            .setMessage("Render'dagi JARVIS_DEVICE_SECRET bilan bir xil qiymatni kiriting (kamida ${ApprovedPlan.MIN_SECRET_LEN} belgi).")
            .setView(input)
            .setPositiveButton("Saqlash") { _, _ ->
                prefs.edit().putString(Config.KEY_SECRET, input.text.toString().trim()).apply()
                refreshBanner()
                post(statusJson())
            }
            .setNegativeButton("Yopish", null)
            .show()
    }

    private fun openAccessibilitySettings() {
        startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
    }

    private fun refreshBanner() {
        when {
            !frontendConfigured ->
                showBanner("MainActivity.kt ichidagi Config.FRONTEND_URL ni o'z GitHub Pages manzilingizga almashtiring.", null)
            !JarvisAccessibilityService.isEnabled(this) ->
                showBanner("Accessibility xizmati yoqilmagan. Bosing va J.A.R.V.I.S ni yoqing.", ::openAccessibilitySettings)
            secret().length < ApprovedPlan.MIN_SECRET_LEN ->
                showBanner("Maxfiy kalit kiritilmagan. Bosing.", ::showSecretDialog)
            else -> banner.visibility = View.GONE
        }
    }

    private fun showBanner(text: String, action: (() -> Unit)?) {
        banner.text = text
        bannerAction = action
        banner.visibility = View.VISIBLE
    }

    private fun secret(): String = prefs.getString(Config.KEY_SECRET, "").orEmpty()

    private fun dp(v: Int): Int = (v * resources.displayMetrics.density).toInt()

    private fun originOf(uri: Uri): String = "${uri.scheme}://${uri.authority}".lowercase()

    private companion object {
        val ACCESSIBILITY_STEPS = setOf("find_click", "input_text", "press", "scroll")
    }
private var briefingTts: android.speech.tts.TextToSpeech? = null
private var briefingTtsReady: Boolean = false

private fun ensureBriefingTts() {
    if (briefingTts != null) return
    briefingTts = android.speech.tts.TextToSpeech(
        this,
        android.speech.tts.TextToSpeech.OnInitListener { status ->
            briefingTtsReady = (status == android.speech.tts.TextToSpeech.SUCCESS)
        }
    )
}

private fun speakBriefingText(text: String) {
    if (text.isBlank()) return
    ensureBriefingTts()
    if (briefingTtsReady) {
        briefingTts?.speak(text, android.speech.tts.TextToSpeech.QUEUE_FLUSH, null, "stark_briefing")
    }
}

private fun getBatteryPercent(): Int {
    return try {
        val bm = getSystemService(android.content.Context.BATTERY_SERVICE) as android.os.BatteryManager
        bm.getIntProperty(android.os.BatteryManager.BATTERY_PROPERTY_CAPACITY)
    } catch (_: Exception) {
        -1
    }
}

fun fetchStarkBriefing(
    city: String = "Samarkand",
    onResult: (String) -> Unit,
    onError: (String) -> Unit
) {
    Thread {
        try {
            val bat = getBatteryPercent()
            val encodedCity = java.net.URLEncoder.encode(city, "UTF-8")
            val urlStr = if (bat >= 0) {
                "https://jarvis-app-7mc2.onrender.com/api/briefing?city=$encodedCity&battery=$bat"
            } else {
                "https://jarvis-app-7mc2.onrender.com/api/briefing?city=$encodedCity"
            }
            val conn = (java.net.URL(urlStr).openConnection() as java.net.HttpURLConnection).apply {
                requestMethod = "GET"
                connectTimeout = 15000
                readTimeout = 15000
            }
            val status = conn.responseCode
            val body = (if (status in 200..299) conn.inputStream else conn.errorStream)
                ?.bufferedReader()?.use { it.readText() }.orEmpty()
            conn.disconnect()

            val json = org.json.JSONObject(body)
            if (status !in 200..299 || json.optBoolean("ok", true) == false) {
                val errMsg = json.optString("detail", "HTTP $status")
                runOnUiThread { onError(errMsg) }
                return@Thread
            }

            val speech = json.optString("speech_text", "").ifBlank {
                listOf(
                    json.optString("timestamp", ""),
                    json.optString("weather", ""),
                    json.optString("memory", "")
                ).filter { it.isNotBlank() }.joinToString(" | ")
            }
            runOnUiThread { onResult(speech) }
        } catch (e: Exception) {
            runOnUiThread { onError(e.message ?: "Briefing xatosi") }
        }
    }.start()
}

fun triggerStarkBriefing(city: String = "Samarkand") {
    showBanner("Briefing yuklanmoqda...", null)
    fetchStarkBriefing(
        city = city,
        onResult = { speech ->
            showBanner(speech, null)
            speakBriefingText(speech)
        },
        onError = { err ->
            showBanner("Briefing xatosi: $err", null)
        }
    )
}
}
