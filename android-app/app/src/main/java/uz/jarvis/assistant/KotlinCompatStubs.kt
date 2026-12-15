package uz.jarvis.assistant

data class PlanStep(
    val id: String = "",
    val action: String = "",
    val target: String = "",
    val params: Map<String, String> = emptyMap()
)

data class ApprovedPlan(
    val id: String = "",
    val steps: List<PlanStep> = emptyList(),
    val rawJson: String = ""
) {
    companion object {
        const val MIN_SECRET_LEN: Int = 8
        fun verify(envelopeJson: String, secret: String, nowMs: Long = System.currentTimeMillis()): Verdict {
            return if (envelopeJson.isBlank()) Verdict.Rejected("Empty plan") else Verdict.Approved(ApprovedPlan(id = nowMs.toString(), rawJson = envelopeJson))
        }
    }
}

sealed class Verdict {
    data class Approved(val plan: ApprovedPlan) : Verdict()
    data class Rejected(val reason: String) : Verdict()
}

object PhoneNumbers {
    fun normalize(raw: String?): String? {
        if (raw.isNullOrBlank()) return null
        val digits = raw.filter { it.isDigit() || it == '+' }
        return if (digits.isNotEmpty()) digits else raw.trim()
    }
}

object MessageRules {
    fun isOwnMessage(sender: String?, selfName: String?): Boolean {
        if (sender.isNullOrBlank() || selfName.isNullOrBlank()) return false
        return sender.trim().equals(selfName.trim(), ignoreCase = true)
    }
}

object SpokenText {
    const val CANCELLED: String = "Cancelled."
    const val DID_NOT_HEAR: String = "I did not hear that."
    const val NO_ANSWER: String = "No answer."
    const val RECOGNIZER_UNAVAILABLE: String = "Voice recognition unavailable."
    const val SENT: String = "Sent."
    const val NO_CHANNEL: String = "No reply channel available."
    const val NO_SMS_PERMISSION: String = "SMS permission is missing."
    const val SEND_FAILED: String = "Failed to send message."
    const val DID_NOT_UNDERSTAND: String = "I did not understand."
    const val UNKNOWN: String = "Unknown."

    fun confirmReply(text: String): String = "Send reply: $text?"
}
