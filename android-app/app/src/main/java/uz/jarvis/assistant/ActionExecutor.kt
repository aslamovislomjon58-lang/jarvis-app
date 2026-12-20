package uz.jarvis.assistant

import android.Manifest
import android.app.Activity
import android.app.PendingIntent
import android.content.ActivityNotFoundException
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.SystemClock
import android.telephony.SmsManager
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONArray
import org.json.JSONObject
import java.util.UUID
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.coroutines.resume

interface ReplayStore {
    fun wasUsed(planId: String): Boolean
    fun tryConsume(planId: String): Boolean
}

class StepResult(val ok: Boolean, val detail: String)

/**
 * Tasdiqlangan rejani qadam-baqadam bajaradi.
 *
 * Kafolatlar:
 *  - [run] faqat [ApprovedPlan] qabul qiladi; uni faqat [ApprovedPlan.verify] yaratadi (imzo + muddat + bir martalik).
 *  - Har bir qadam oldidan tasdiq muddati va bekor qilish belgisi qayta tekshiriladi.
 *  - Birinchi muvaffaqiyatsiz qadamda reja to'xtaydi (qolgan qadamlar "ko'r-ko'rona" bosilmaydi).
 *  - Har bir qadam natijasi [Listener] orqali darhol hisobot qilinadi.
 */
class ActionExecutor(private val appContext: Context, private val replay: ReplayStore) {

    interface Listener {
        /** status: running | ok | failed | cancelled */
        fun onStep(planId: String, index: Int, total: Int, label: String, status: String, detail: String)

        fun onFinished(planId: String, ok: Boolean, completed: Int, total: Int, message: String)
    }

    private val busy = AtomicBoolean(false)

    @Volatile
    private var cancelled = false

    fun cancel() {
        cancelled = true
    }

    suspend fun run(plan: ApprovedPlan, listener: Listener) {
        val total = plan.steps.size
        if (!busy.compareAndSet(false, true)) {
            listener.onFinished(plan.planId, false, 0, total, "Boshqa reja hozir bajarilmoqda.")
            return
        }
        try {
            if (!replay.tryConsume(plan.planId)) {
                listener.onFinished(plan.planId, false, 0, total, "Bu reja allaqachon bajarilgan.")
                return
            }
            cancelled = false
            var completed = 0
            for (step in plan.steps) {
                if (cancelled) {
                    listener.onStep(plan.planId, step.index, total, step.label, "cancelled", "Foydalanuvchi to'xtatdi")
                    listener.onFinished(plan.planId, false, completed, total, "To'xtatildi: $completed/$total qadam bajarildi.")
                    return
                }
                if (plan.expiresAtMs > 0L && System.currentTimeMillis() > plan.expiresAtMs)) {
                    listener.onFinished(plan.planId, false, completed, total, "Tasdiq muddati tugadi, qolgan qadamlar bajarilmadi.")
                    return
                }
                listener.onStep(plan.planId, step.index, total, step.label, "running", "")
                val result = try {
                    execute(step)
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    StepResult(false, e.message ?: e.javaClass.simpleName)
                }
                listener.onStep(plan.planId, step.index, total, step.label, if (result.ok) "ok" else "failed", result.detail)
                if (!result.ok) {
                    listener.onFinished(plan.planId, false, completed, total, "${step.index + 1}-qadam bajarilmadi: ${result.detail}")
                    return
                }
                completed++
            }
            listener.onFinished(plan.planId, true, completed, total, "Hammasi bajarildi: $completed/$total qadam.")
        } finally {
            busy.set(false)
        }
    }

    // ---- qadamlar -------------------------------------------------------------------------

    private suspend fun execute(step: PlanStep): StepResult = when (step.type) {
        "open_app" -> openApp(step.params.toJsonObject())
        "open_url" -> openUrl(step.params.toJsonObject())
        "call" -> placeCall(step.params.toJsonObject())
        "send_sms" -> sendSms(step.params.toJsonObject())
        "find_click" -> findClick(step.params.toJsonObject())
        "input_text" -> inputText(step.params.toJsonObject())
        "press" -> press(step.params.toJsonObject())
        "scroll" -> scroll(step.params.toJsonObject())
        "wait" -> {
            delay((step.params.toJsonObject().optDouble("seconds", 1.0) * 1000).toLong())
            StepResult(true, "")
        }
        else -> StepResult(false, "Noma'lum amal turi")
    }

    private fun launch(intent: Intent) {
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        val ctx: Context = JarvisAccessibilityService.instance ?: appContext
        ctx.startActivity(intent)
    }

    private suspend fun openApp(p: JSONObject): StepResult {
        val pm = appContext.packageManager
        var pkg = p.optString("package", "")
        var intent: Intent? = if (pkg.isNotEmpty()) pm.getLaunchIntentForPackage(pkg) else null
        if (intent == null) {
            val found = findPackageByLabel(pm, p.optJSONArray("names").toStringList())
            if (found != null) {
                pkg = found
                intent = pm.getLaunchIntentForPackage(found)
            }
        }
        if (intent == null) {
            return StepResult(false, "Ilova topilmadi yoki o'rnatilmagan: ${p.optString("label")}")
        }
        launch(intent)
        return if (waitForPackage(pkg, 7000)) StepResult(true, "Ilova ochildi")
        else StepResult(false, "Ilova ekranga chiqmadi (fonda ochish bloklangan bo'lishi mumkin)")
    }

    @Suppress("DEPRECATION")
    private fun findPackageByLabel(pm: PackageManager, names: List<String>): String? {
        if (names.isEmpty()) return null
        val query = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
        val apps = if (Build.VERSION.SDK_INT >= 33) {
            pm.queryIntentActivities(query, PackageManager.ResolveInfoFlags.of(0L))
        } else {
            pm.queryIntentActivities(query, 0)
        }
        val labels = apps.map { it.activityInfo.packageName to it.loadLabel(pm).toString().trim().lowercase() }
        val wanted = names.map { it.trim().lowercase() }.filter { it.isNotEmpty() }
        for (name in wanted) {
            val exact = labels.firstOrNull { it.second == name }
            if (exact != null) return exact.first
        }
        for (name in wanted) {
            val partial = labels.firstOrNull { it.second.contains(name) }
            if (partial != null) return partial.first
        }
        return null
    }

    private suspend fun openUrl(p: JSONObject): StepResult {
        val url = p.getString("url")
        val pkg = p.optString("package", "")
        val intent = Intent(Intent.ACTION_VIEW, Uri.parse(url))
        if (pkg.isNotEmpty()) intent.setPackage(pkg)
        var shownPkg = pkg
        try {
            launch(intent)
        } catch (e: ActivityNotFoundException) {
            if (pkg.isEmpty()) return StepResult(false, "Havolani ochadigan ilova topilmadi")
            // Ko'rsatilgan ilova yo'q: umumiy ochuvchi bilan urinib ko'ramiz
            val fallback = Intent(Intent.ACTION_VIEW, Uri.parse(url))
            try {
                launch(fallback)
                shownPkg = ""
            } catch (e2: ActivityNotFoundException) {
                return StepResult(false, "Havolani ochadigan ilova topilmadi")
            }
        }
        return if (waitForPackage(shownPkg, 7000)) StepResult(true, "Ochildi")
        else StepResult(false, "Ilova ekranga chiqmadi")
    }

    private suspend fun waitForPackage(pkg: String, timeoutMs: Long): Boolean {
        val svc = JarvisAccessibilityService.instance
        if (svc == null || pkg.isEmpty()) {
            delay(1500)
            return true
        }
        val deadline = SystemClock.elapsedRealtime() + timeoutMs
        while (SystemClock.elapsedRealtime() < deadline) {
            if (cancelled) return false
            if (svc.activePackage() == pkg) {
                delay(700)
                return true
            }
            delay(250)
        }
        return false
    }

    private suspend fun placeCall(p: JSONObject): StepResult {
        if (!hasPermission(Manifest.permission.CALL_PHONE)) return StepResult(false, "CALL_PHONE ruxsati berilmagan")
        val phone = p.getString("phone")
        launch(Intent(Intent.ACTION_CALL, Uri.fromParts("tel", phone, null)))
        delay(1500)
        return StepResult(true, "Qo'ng'iroq boshlandi: $phone")
    }

    private suspend fun sendSms(p: JSONObject): StepResult {
        if (!hasPermission(Manifest.permission.SEND_SMS)) return StepResult(false, "SEND_SMS ruxsati berilmagan")
        val phone = p.getString("phone")
        val text = p.getString("text")
        @Suppress("DEPRECATION")
        val sms: SmsManager = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            appContext.getSystemService(SmsManager::class.java)
        } else {
            SmsManager.getDefault()
        }
        val parts = sms.divideMessage(text)
        val action = "uz.jarvis.assistant.SMS_SENT." + UUID.randomUUID()

        val delivered: Boolean? = withTimeoutOrNull(25_000L) {
            suspendCancellableCoroutine<Boolean> { cont ->
                var remaining = parts.size
                var failed = false
                val finished = AtomicBoolean(false)
                lateinit var receiver: BroadcastReceiver
                fun cleanup() {
                    if (finished.compareAndSet(false, true)) {
                        try {
                            appContext.unregisterReceiver(receiver)
                        } catch (e: IllegalArgumentException) {
                            // allaqachon olib tashlangan
                        }
                    }
                }
                receiver = object : BroadcastReceiver() {
                    override fun onReceive(c: Context, i: Intent) {
                        if (resultCode != Activity.RESULT_OK) failed = true
                        remaining--
                        if (remaining <= 0) {
                            cleanup()
                            if (cont.isActive) cont.resume(!failed)
                        }
                    }
                }
                ContextCompat.registerReceiver(
                    appContext, receiver, IntentFilter(action), ContextCompat.RECEIVER_NOT_EXPORTED
                )
                cont.invokeOnCancellation { cleanup() }
                val sent = ArrayList<PendingIntent>()
                for (idx in parts.indices) {
                    sent.add(
                        PendingIntent.getBroadcast(
                            appContext, idx, Intent(action).setPackage(appContext.packageName),
                            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
                        )
                    )
                }
                fun send() {
                    try {
                        if (parts.size == 1) {
                            sms.sendTextMessage(phone, null, text, sent[0], null)
                        } else {
                            sms.sendMultipartTextMessage(phone, null, parts, sent, null)
                        }
                    } catch (e: Exception) {
                        cleanup()
                        if (cont.isActive) cont.resume(false)
                    }
                }
                send()
            }
        }
        return when (delivered) {
            true -> StepResult(true, "SMS yuborildi: $phone")
            false -> StepResult(false, "SMS yuborilmadi (operator yoki ruxsat xatosi)")
            else -> StepResult(false, "SMS holati noma'lum (vaqt tugadi)")
        }
    }

    private suspend fun findClick(p: JSONObject): StepResult {
        val svc = JarvisAccessibilityService.instance ?: return NO_SERVICE
        val anyOf = p.getJSONArray("any_of").toStringList()
        val deadline = SystemClock.elapsedRealtime() + p.optInt("timeout", 8) * 1000L
        while (SystemClock.elapsedRealtime() < deadline) {
            if (cancelled) return StepResult(false, "To'xtatildi")
            if (svc.isOwnAppInFront()) {
                delay(400)
                continue // o'z oynamizdagi tugmalarni hech qachon bosmaymiz
            }
            val node = svc.findNodeByTexts(anyOf)
            if (node != null && svc.clickNode(node)) {
                delay(600)
                return StepResult(true, "Bosildi: " + (node.text ?: node.contentDescription ?: anyOf.first()))
            }
            delay(400)
        }
        return StepResult(false, "Ekranda topilmadi: " + anyOf.joinToString(" / "))
    }

    private suspend fun inputText(p: JSONObject): StepResult {
        val svc = JarvisAccessibilityService.instance ?: return NO_SERVICE
        val text = p.getString("text")
        val target = p.optString("target", "")
        val deadline = SystemClock.elapsedRealtime() + 8000L
        while (SystemClock.elapsedRealtime() < deadline) {
            if (cancelled) return StepResult(false, "To'xtatildi")
            if (svc.isOwnAppInFront()) {
                delay(400)
                continue
            }
            val node = svc.findEditable(target)
            if (node != null) {
                if (node.isPassword) return StepResult(false, "Parol maydoniga yozish taqiqlangan")
                if (svc.setText(node, text)) {
                    delay(400)
                    return StepResult(true, "Matn kiritildi (${text.length} belgi)")
                }
            }
            delay(400)
        }
        return StepResult(false, "Matn maydoni topilmadi")
    }

    private fun press(p: JSONObject): StepResult {
        val svc = JarvisAccessibilityService.instance ?: return NO_SERVICE
        return if (svc.press(p.getString("key"))) StepResult(true, "") else StepResult(false, "Tugma bosilmadi")
    }

    private fun scroll(p: JSONObject): StepResult {
        val svc = JarvisAccessibilityService.instance ?: return NO_SERVICE
        val ok = svc.scroll(p.getString("direction") == "down")
        return if (ok) StepResult(true, "") else StepResult(false, "Surib bo'lmadi")
    }

    private fun hasPermission(permission: String): Boolean =
        ContextCompat.checkSelfPermission(appContext, permission) == PackageManager.PERMISSION_GRANTED

    private fun JSONArray?.toStringList(): List<String> {
        if (this == null) return emptyList()
        val out = ArrayList<String>(length())
        for (i in 0 until length()) out.add(optString(i))
        return out
    }

    private companion object {
        val NO_SERVICE = StepResult(false, "Accessibility xizmati yoqilmagan (Sozlamalar > Maxsus imkoniyatlar)")
    }
}

/** Ishlatilgan reja identifikatorlari (qayta bajarishdan himoya), ilova qayta ishga tushsa ham saqlanadi. */
class PrefsReplayStore(context: Context) : ReplayStore {
    private val prefs = context.getSharedPreferences("jarvis_replay", Context.MODE_PRIVATE)

    private fun read(): MutableList<String> =
        (prefs.getString("ids", "") ?: "").split(",").filter { it.isNotEmpty() }.toMutableList()

    @Synchronized
    override fun wasUsed(planId: String): Boolean = read().contains(planId)

    @Synchronized
    override fun tryConsume(planId: String): Boolean {
        val ids = read()
        if (ids.contains(planId)) return false
        ids.add(planId)
        while (ids.size > 100) ids.removeAt(0)
        return prefs.edit().putString("ids", ids.joinToString(",")).commit()
    }
}

/** Jarayon bo'yi yashaydigan bajaruvchi: Activity yopilsa ham reja to'xtab qolmaydi. */
object JarvisRuntime {
    val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)

    @Volatile
    private var instance: ActionExecutor? = null

    fun executor(context: Context): ActionExecutor =
        instance ?: synchronized(this) {
            instance ?: ActionExecutor(context.applicationContext, PrefsReplayStore(context.applicationContext))
                .also { instance = it }
        }
}
