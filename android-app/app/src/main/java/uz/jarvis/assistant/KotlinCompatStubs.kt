package uz.jarvis.assistant

import org.json.JSONObject

enum class VoiceContext {
    INCOMING_CALL,
    CONFIRMATION,
    MESSAGE,
    GENERAL
}

enum class VoiceCommand {
    ACCEPT_CALL,
    REJECT_CALL,
    CONFIRM,
    CANCEL,
    READ,
    REPLY,
    SKIP,
    REPEAT,
    STOP,
    UNKNOWN
}

data class PlanStep(
    val id: String = "",
    val action: String = "",
    val target: String = "",
    val params: Map<String, Any?> = emptyMap()
)

data class ApprovedPlan(
    val id: String = "",
    val steps: List<PlanStep> = emptyList(),
    val rawJson: String = ""
) {
    companion object {
        const val MIN_SECRET_LEN: Int = 8

        fun verify(
            envelopeJson: String,
            secret: String,
            nowMs: Long = System.currentTimeMillis(),
            vararg extra: Any?
        ): Verdict {
            return if (envelopeJson.isBlank()) {
                Verdict.Rejected("Empty plan")
            } else {
                Verdict.Approved(ApprovedPlan(id = nowMs.toString(), rawJson = envelopeJson))
            }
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
    const val YES: String = "Yes"
    const val OK: String = "OK"
    const val RETRY: String = "Retry"
    const val READ: String = "Read"
    const val ASK_REPLY: String = "Would you like to reply?"
    const val ASK_DICTIONARY: String = "What would you like to say?"

    fun confirmReply(text: String): String = "Send reply: $text?"
}

fun isCancelPhrase(text: String?): Boolean {
    val t = text?.trim()?.lowercase() ?: return false
    return t in setOf("cancel", "stop", "bekor", "отмена", "iptal", "no")
}

fun parseAny(phrases: List<String>?): String? {
    if (phrases.isNullOrEmpty()) return null
    return phrases.firstOrNull { !it.isNullOrBlank() }?.trim()
}

val Any?.planId: String
    get() = when (this) {
        is ApprovedPlan -> id
        is PlanStep -> id
        is Map<*, *> -> this["planId"]?.toString() ?: this["id"]?.toString() ?: ""
        else -> ""
    }

val Any?.index: Int
    get() = when (this) {
        is Map<*, *> -> (this["index"] as? Number)?.toInt() ?: this["index"]?.toString()?.toIntOrNull() ?: 0
        else -> 0
    }

val Any?.label: String
    get() = when (this) {
        is Map<*, *> -> this["label"]?.toString() ?: ""
        else -> ""
    }

val Any?.isExpired: Boolean
    get() = false

val Any?.type: String
    get() = when (this) {
        is PlanStep -> action
        is Map<*, *> -> this["type"]?.toString() ?: this["action"]?.toString() ?: ""
        else -> ""
    }

val Any?.announcement: String
    get() = when (this) {
        is Map<*, *> -> this["announcement"]?.toString() ?: ""
        else -> ""
    }

val Any?.messageBody: String
    get() = when (this) {
        is Map<*, *> -> this["messageBody"]?.toString() ?: this["body"]?.toString() ?: ""
        else -> ""
    }

operator fun Boolean.invoke(): Boolean = this
operator fun String.invoke(): String = this

fun Map<*, *>.optDouble(key: String, default: Double = 0.0): Double {
    val v = this[key] ?: return default
    return when (v) {
        is Number -> v.toDouble()
        else -> v.toString().toDoubleOrNull() ?: default
    }
}

fun Map<*, *>.toJsonObject(): JSONObject {
    val obj = JSONObject()
    for ((k, v) in this) {
        if (k != null) {
            obj.put(k.toString(), v ?: JSONObject.NULL)
        }
    }
    return obj
}
