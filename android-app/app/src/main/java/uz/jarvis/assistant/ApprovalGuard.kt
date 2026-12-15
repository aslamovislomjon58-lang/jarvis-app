package uz.jarvis.assistant

/**
 * Haydovchi xavfsizligi uchun muhim amallar turi.
 *
 * @property requiresConfirmation true bo'lsa amal darhol bajarilmaydi: avval J.A.R.V.I.S nimani bajarishini
 *   o'qib beradi, haydovchi "ha" deydi, shundan keyingina bajariladi.
 * @property ttlMs tasdiq kutish muddati. Muddat o'tsa amal bekor bo'ladi (eskirgan "ha" yuborib yubormaydi).
 */
enum class GuardedKind(val requiresConfirmation: Boolean, val ttlMs: Long) {
    SEND_REPLY(requiresConfirmation = true, ttlMs = 20_000L),
    ACCEPT_CALL(requiresConfirmation = false, ttlMs = 0L),
    REJECT_CALL(requiresConfirmation = false, ttlMs = 0L)
}

sealed class GuardResult {
    /** Amal bajarildi. */
    object Executed : GuardResult()

    /** Tasdiq kutilmoqda: haydovchiga [summary] o'qib berilib, "ha / yo'q" so'raladi. */
    data class AwaitingConfirmation(val kind: GuardedKind, val summary: String) : GuardResult()

    /** Shart bajarilmadi (masalan qo'ng'iroq endi jiringlamayapti): hech narsa qilinmadi. */
    object PreconditionFailed : GuardResult()

    /** Bir xil buyruq juda tez takrorlandi: e'tiborsiz qoldirildi. */
    object Debounced : GuardResult()

    /** Tasdiq muddati o'tib ketgan edi. */
    object Expired : GuardResult()

    /** Tasdiqlanadigan amal yo'q. */
    object NothingPending : GuardResult()

    /** Amal chaqirildi, lekin muvaffaqiyatsiz tugadi (false qaytardi yoki xato berdi). */
    object ActionFailed : GuardResult()
}

/**
 * Muhim amallarni xato-xavfsiz bajaradigan qo'riqchi.
 *
 * Kafolatlar:
 *  1. Bir vaqtda faqat bitta kutilayotgan amal bor; yangisi eskisini bekor qiladi.
 *  2. Tasdiqlanadigan amalning mazmuni (kimga, qanday matn) so'rov paytida qotiriladi: haydovchi eshitgan
 *     narsa aynan yuboriladi.
 *  3. Tasdiq bir marta ishlaydi: ikkinchi "ha" ikki marta yubormaydi.
 *  4. Bajarilish paytida [precondition] qayta tekshiriladi (masalan CallMonitor.isRinging), chunki
 *     CallController.reject() faol qo'ng'iroqni ham uzib qo'yishi mumkin.
 *  5. Tasdiq muddati o'tsa hech narsa bajarilmaydi.
 *
 * Oqim xavfsizligi: barcha metodlar sinxronlangan. Amalning o'zi qulf tashqarisida, chaqiruvchi oqimida
 * bajariladi (uzoq ishni chaqiruvchi o'zi fon oqimiga o'tkazadi).
 */
class ApprovalGuard(
    /** Monoton vaqt manbai (millisekund). Sinov uchun almashtiriladi. */
    private val clock: () -> Long = { System.nanoTime() / 1_000_000L }
) {
    private class Pending(
        val kind: GuardedKind,
        val summary: String,
        val deadline: Long,
        val precondition: () -> Boolean,
        val action: () -> Boolean
    )

    private val lock = Any()
    private var pending: Pending? = null
    private var lastKind: GuardedKind? = null
    private var lastExecutedAt: Long = 0L

    /**
     * Amalni topshiradi.
     *
     * @param precondition bajarilish paytida ham to'g'ri bo'lishi shart bo'lgan holat tekshiruvi.
     * @param action amalning o'zi; true = muvaffaqiyatli.
     */
    fun submit(
        kind: GuardedKind,
        summary: String,
        precondition: () -> Boolean = { true },
        action: () -> Boolean
    ): GuardResult {
        val now = clock()
        if (kind.requiresConfirmation) {
            synchronized(lock) {
                pending = Pending(kind, summary, now + kind.ttlMs, precondition, action)
            }
            return GuardResult.AwaitingConfirmation(kind, summary)
        }
        synchronized(lock) {
            if (lastKind == kind && now - lastExecutedAt in 0..DEBOUNCE_MS) return GuardResult.Debounced
        }
        if (!safeCheck(precondition)) return GuardResult.PreconditionFailed
        val outcome = run(action)
        if (outcome == GuardResult.Executed) {
            synchronized(lock) {
                lastKind = kind
                lastExecutedAt = now
            }
        }
        return outcome
    }

    /** Haydovchi "ha" dedi. */
    fun confirm(): GuardResult {
        val now = clock()
        val taken = synchronized(lock) {
            val current = pending
            pending = null // avval tozalaymiz: ikkinchi "ha" hech narsa topmaydi
            current
        } ?: return GuardResult.NothingPending

        if (now > taken.deadline) return GuardResult.Expired
        if (!safeCheck(taken.precondition)) return GuardResult.PreconditionFailed
        return run(taken.action)
    }

    /** Haydovchi "yo'q" dedi yoki holat o'zgardi. true = bekor qilinadigan amal bor edi. */
    fun cancel(): Boolean = synchronized(lock) {
        val had = pending != null
        pending = null
        had
    }

    /** Kutilayotgan amalning matni (eskirgan bo'lsa null va tozalanadi). */
    fun pendingSummary(): String? = synchronized(lock) {
        val current = pending ?: return@synchronized null
        if (clock() > current.deadline) {
            pending = null
            null
        } else current.summary
    }

    fun hasPending(): Boolean = pendingSummary() != null

    private fun safeCheck(check: () -> Boolean): Boolean = try {
        check()
    } catch (e: Exception) {
        false
    }

    private fun run(action: () -> Boolean): GuardResult = try {
        if (action()) GuardResult.Executed else GuardResult.ActionFailed
    } catch (e: Exception) {
        GuardResult.ActionFailed
    }

    private companion object {
        const val DEBOUNCE_MS = 1_500L
    }
}
