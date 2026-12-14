package uz.jarvis.assistant

import android.Manifest
import android.app.PendingIntent
import android.app.RemoteInput
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.Bundle
import android.telephony.SmsManager

/** Javob yuborish natijasi. */
sealed class ReplyResult {
    object Sent : ReplyResult()
    object NoChannel : ReplyResult()
    object PermissionMissing : ReplyResult()
    class Failed(val reason: String) : ReplyResult()
}

/**
 * Javobni yuboradi. Bu funksiyani faqat haydovchi javob matnini ovozda tasdiqlagandan keyin chaqiring.
 *
 * Yo'llar:
 *  1) RemoteInput: bildirishnomaning o'zidagi "Javob" tugmasi, ilova javobni o'zi yuboradi.
 *  2) SMS: bildirishnomada raqam ko'ringan SMS uchun SmsManager (SEND_SMS ruxsati bo'lsa).
 */
object ReplySender {

    const val MAX_REPLY_CHARS = 500
    private const val ECHO_WINDOW_MS = 2 * 60 * 1000L

    private class SentRecord(val packageName: String, val text: String, val at: Long)

    private val recent = ArrayList<SentRecord>()

    fun send(context: Context, message: IncomingMessage, rawText: String): ReplyResult {
        val text = rawText.trim().take(MAX_REPLY_CHARS)
        if (text.isEmpty()) return ReplyResult.Failed("Javob matni bo'sh.")

        val result = when (val channel = message.reply) {
            is ReplyChannel.RemoteInputReply -> sendViaRemoteInput(context, channel, text)
            is ReplyChannel.SmsReply -> sendSms(context, channel.phoneNumber, text)
            is ReplyChannel.Demo -> ReplyResult.Sent
            is ReplyChannel.None -> ReplyResult.NoChannel
        }
        if (result is ReplyResult.Sent && message.reply !is ReplyChannel.Demo) {
            remember(message.packageName, text)
        }
        return result
    }

    /**
     * Ilova javobimizni bildirishnomada qayta ko'rsatganda, uni yangi xabar deb e'lon qilib yubormaslik uchun:
     * yaqinda o'zimiz yuborgan matnning aynan o'zi bo'lsa true.
     */
    fun isEchoOfRecentReply(packageName: String, text: String, now: Long = System.currentTimeMillis()): Boolean =
        synchronized(recent) {
            prune(now)
            recent.any { it.packageName == packageName && it.text.equals(text.trim(), ignoreCase = true) }
        }

    // ---- RemoteInput ---------------------------------------------------------------------------

    private fun sendViaRemoteInput(
        context: Context,
        channel: ReplyChannel.RemoteInputReply,
        text: String
    ): ReplyResult {
        val pendingIntent = channel.action.actionIntent
            ?: return ReplyResult.Failed("Javob tugmasi topilmadi.")
        return try {
            val fillIn = Intent()
            val answers = Bundle()
            answers.putCharSequence(channel.remoteInput.resultKey, text)
            RemoteInput.addResultsToIntent(arrayOf(channel.remoteInput), fillIn, answers)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                RemoteInput.setResultsSource(fillIn, RemoteInput.SOURCE_FREE_FORM_INPUT)
            }
            pendingIntent.send(context, 0, fillIn)
            ReplyResult.Sent
        } catch (e: PendingIntent.CanceledException) {
            ReplyResult.Failed("Bildirishnoma yopilgan: javob yuborilmadi.")
        } catch (e: Exception) {
            ReplyResult.Failed(e.message ?: "Javob yuborilmadi.")
        }
    }

    // ---- SMS -------------------------------------------------------------------------------------

    private fun sendSms(context: Context, phoneNumber: String, text: String): ReplyResult {
        if (!PermissionHelper.isGranted(context, Manifest.permission.SEND_SMS)) {
            return ReplyResult.PermissionMissing
        }
        val sms = smsManager(context) ?: return ReplyResult.Failed("Bu qurilmada SMS yuborib bo'lmaydi.")
        return try {
            val parts = sms.divideMessage(text)
            if (parts.size > 1) {
                sms.sendMultipartTextMessage(phoneNumber, null, parts, null, null)
            } else {
                sms.sendTextMessage(phoneNumber, null, text, null, null)
            }
            ReplyResult.Sent
        } catch (e: Exception) {
            ReplyResult.Failed(e.message ?: "SMS yuborilmadi.")
        }
    }

    @Suppress("DEPRECATION")
    private fun smsManager(context: Context): SmsManager? =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            context.getSystemService(SmsManager::class.java)
        } else {
            SmsManager.getDefault()
        }

    // ---- yaqinda yuborilganlarni eslab qolish -----------------------------------------------------

    private fun remember(packageName: String, text: String) {
        val now = System.currentTimeMillis()
        synchronized(recent) {
            prune(now)
            recent.add(SentRecord(packageName, text.trim(), now))
        }
    }

    private fun prune(now: Long) {
        recent.removeAll { now - it.at > ECHO_WINDOW_MS }
    }
}
