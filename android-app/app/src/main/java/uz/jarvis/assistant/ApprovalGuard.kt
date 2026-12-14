package uz.jarvis.assistant

import org.json.JSONException
import org.json.JSONObject
import java.security.MessageDigest
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/**
 * Tasdiq darvozasi.
 *
 * ActionExecutor faqat [ApprovedPlan] qabul qiladi, [ApprovedPlan] esa faqat [ApprovedPlan.verify]
 * orqali yaratiladi (konstruktor private). Demak, backend foydalanuvchi tasdiqlagandan keyin
 * imzolagan sxemasiz telefonda hech qanday amal bajarilmaydi.
 *
 * Imzo formati (backend/device_agent.py bilan bir xil):
 *   signature = HMAC-SHA256(secret, "exec." + plan_id + "." + expires_at + "." + payload)  (hex, kichik harf)
 * `payload` — imzolangan xom JSON matni; u o'zgartirilmasdan o'qiladi.
 *
 * Bu fayl Android API'siz (faqat org.json va javax.crypto), shuning uchun JVM'da ham sinab ko'rish mumkin.
 */
class PlanStep(
    val index: Int,
    val type: String,
    val risk: String,
    val label: String,
    val params: JSONObject
)

interface ReplayStore {
    /** Reja avval ishlatilganmi (faqat o'qish). */
    fun wasUsed(planId: String): Boolean

    /** Atomik: ishlatilmagan bo'lsa belgilaydi va true qaytaradi, aks holda false. */
    fun tryConsume(planId: String): Boolean
}

sealed class Verdict {
    class Approved(val plan: ApprovedPlan) : Verdict()
    class Rejected(val reason: String) : Verdict()
}

class ApprovedPlan private constructor(
    val planId: String,
    val title: String,
    val expiresAt: Long,
    val steps: List<PlanStep>
) {
    fun isExpired(nowSec: Long): Boolean = nowSec >= expiresAt

    companion object {
        const val MIN_SECRET_LEN = 16
        const val MAX_STEPS = 12
        private const val MAX_FUTURE_SEC = 7200L

        private val PHONE = Regex("^\\+\\d{8,15}$")
        private val PACKAGE = Regex("^[A-Za-z][A-Za-z0-9_]*(\\.[A-Za-z0-9_]+)+$")
        private val SCHEME = Regex("^([A-Za-z][A-Za-z0-9+.-]*):")
        private val URL_SCHEMES = setOf("https", "http", "tg", "market")
        private val KEYS = setOf("back", "home", "recents")
        private val DIRECTIONS = setOf("up", "down")
        private val TYPES = setOf(
            "open_app", "open_url", "call", "send_sms", "find_click", "input_text", "press", "scroll", "wait"
        )

        fun hmacHex(secret: String, message: String): String {
            val mac = Mac.getInstance("HmacSHA256")
            mac.init(SecretKeySpec(secret.toByteArray(Charsets.UTF_8), "HmacSHA256"))
            val raw = mac.doFinal(message.toByteArray(Charsets.UTF_8))
            val sb = StringBuilder(raw.size * 2)
            for (b in raw) sb.append(String.format("%02x", b))
            return sb.toString()
        }

        /**
         * @param envelopeJson backend `execute` javobining `plan_id`, `expires_at`, `payload`,
         *        `signature`, `approved` maydonlari bor JSON obyekti.
         */
        fun verify(envelopeJson: String, secret: String, nowSec: Long, replay: ReplayStore): Verdict {
            if (secret.length < MIN_SECRET_LEN) {
                return Verdict.Rejected("Maxfiy kalit kiritilmagan (kamida $MIN_SECRET_LEN belgi). Menyu > Sozlamalar.")
            }
            val env = try {
                JSONObject(envelopeJson)
            } catch (e: JSONException) {
                return Verdict.Rejected("Ijro sxemasi o'qilmadi.")
            }
            if (!env.optBoolean("approved", false)) {
                return Verdict.Rejected("Tasdiq yo'q (approved: true emas). Hech narsa bajarilmaydi.")
            }
            val planId = env.optString("plan_id", "")
            val payload = env.optString("payload", "")
            val signature = env.optString("signature", "")
            val expiresAt = env.optLong("expires_at", 0L)
            if (planId.isEmpty() || payload.isEmpty() || signature.isEmpty() || expiresAt <= 0L) {
                return Verdict.Rejected("Ijro sxemasi to'liq emas.")
            }

            // 1. Imzo (doimiy vaqtli solishtirish)
            val expected = hmacHex(secret, "exec.$planId.$expiresAt.$payload")
            val same = MessageDigest.isEqual(
                expected.toByteArray(Charsets.UTF_8), signature.trim().toByteArray(Charsets.UTF_8)
            )
            if (!same) {
                return Verdict.Rejected("Imzo noto'g'ri: sxema o'zgartirilgan yoki maxfiy kalit serverdagi bilan bir xil emas.")
            }

            // 2. Muddat
            if (nowSec >= expiresAt) {
                return Verdict.Rejected("Tasdiqning muddati tugagan. Buyruqni qaytadan bering.")
            }
            if (expiresAt - nowSec > MAX_FUTURE_SEC) {
                return Verdict.Rejected("Telefon vaqti noto'g'ri. Sozlamalarda avtomatik vaqtni yoqing.")
            }

            // 3. Bir martalik
            if (replay.wasUsed(planId)) {
                return Verdict.Rejected("Bu reja allaqachon bajarilgan.")
            }

            // 4. Mazmun (imzolangan bo'lsa ham qayta tekshiramiz)
            val data = try {
                JSONObject(payload)
            } catch (e: JSONException) {
                return Verdict.Rejected("Reja mazmuni o'qilmadi.")
            }
            if (data.optString("plan_id", "") != planId) {
                return Verdict.Rejected("Reja identifikatori mos kelmadi.")
            }
            val arr = data.optJSONArray("steps")
            if (arr == null || arr.length() < 1 || arr.length() > MAX_STEPS) {
                return Verdict.Rejected("Qadamlar soni noto'g'ri.")
            }
            val steps = ArrayList<PlanStep>(arr.length())
            for (i in 0 until arr.length()) {
                val s = arr.optJSONObject(i) ?: return Verdict.Rejected("${i + 1}-qadam o'qilmadi.")
                val type = s.optString("type", "")
                val params = s.optJSONObject("params") ?: return Verdict.Rejected("${i + 1}-qadamda parametrlar yo'q.")
                val problem = validateStep(type, params)
                if (problem != null) return Verdict.Rejected("${i + 1}-qadam rad etildi: $problem")
                steps.add(PlanStep(i, type, s.optString("risk", "high"), s.optString("label", type), params))
            }
            return Verdict.Approved(ApprovedPlan(planId, data.optString("title", ""), expiresAt, steps))
        }

        private fun validateStep(type: String, p: JSONObject): String? {
            if (type !in TYPES) return "noma'lum amal turi"
            when (type) {
                "open_app" -> {
                    val pkg = p.optString("package", "")
                    if (pkg.isNotEmpty() && !PACKAGE.matches(pkg)) return "noto'g'ri package"
                    val names = p.optJSONArray("names")
                    if (pkg.isEmpty() && (names == null || names.length() == 0)) return "ilova nomi yo'q"
                }
                "open_url" -> {
                    val url = p.optString("url", "")
                    val scheme = SCHEME.find(url)?.groupValues?.get(1) ?: return "noto'g'ri havola"
                    if (URL_SCHEMES.none { it.equals(scheme, ignoreCase = true) }) return "'$scheme' sxemasi ruxsat etilmagan"
                    if (url.length > 1500 || url.any { it.isWhitespace() }) return "noto'g'ri havola"
                    val pkg = p.optString("package", "")
                    if (pkg.isNotEmpty() && !PACKAGE.matches(pkg)) return "noto'g'ri package"
                }
                "call" -> if (!PHONE.matches(p.optString("phone", ""))) return "noto'g'ri telefon raqami"
                "send_sms" -> {
                    if (!PHONE.matches(p.optString("phone", ""))) return "noto'g'ri telefon raqami"
                    val text = p.optString("text", "")
                    if (text.isEmpty() || text.length > 640) return "SMS matni bo'sh yoki juda uzun"
                }
                "find_click" -> {
                    val a = p.optJSONArray("any_of")
                    if (a == null || a.length() < 1 || a.length() > 6) return "bosiladigan matn yo'q"
                }
                "input_text" -> {
                    val text = p.optString("text", "")
                    if (text.isEmpty() || text.length > 1000) return "matn bo'sh yoki juda uzun"
                }
                "press" -> if (p.optString("key", "") !in KEYS) return "noto'g'ri tugma"
                "scroll" -> if (p.optString("direction", "") !in DIRECTIONS) return "noto'g'ri yo'nalish"
                "wait" -> {
                    val sec = p.optDouble("seconds", -1.0)
                    if (sec < 0.0 || sec > 10.0) return "kutish vaqti noto'g'ri"
                }
            }
            return null
        }
    }
}
