package uz.jarvis.assistant

import android.app.Notification
import android.app.Person
import android.content.Context
import android.os.Build
import android.os.Bundle
import android.provider.Telephony
import android.service.notification.StatusBarNotification

/**
 * StatusBarNotification'dan faqat kerakli maydonlarni (yuboruvchi, matn, ilova, javob yo'li) ajratib oladi.
 * Xabar bo'lmagan bildirishnomalar (doimiy, guruh xulosasi, qo'ng'iroq, like va h.k.) null qaytaradi.
 *
 * Bu obyekt hech narsani saqlamaydi va hech qayerga yubormaydi.
 */
object MessageNotificationParser {

    private const val UNKNOWN_SENDER = "noma'lum"
    private const val EXTRA_KEY_TEXT = "text"
    private const val EXTRA_KEY_SENDER = "sender"

    private class Content(val sender: String, val text: String, val groupTitle: String?)

    private class StyledMessage(val sender: String?, val text: String)

    fun parse(context: Context, sbn: StatusBarNotification, includeOtherApps: Boolean): IncomingMessage? {
        val packageName = sbn.packageName ?: return null
        if (packageName == context.packageName) return null

        val notification = sbn.notification ?: return null
        val flags = notification.flags
        if ((flags and Notification.FLAG_GROUP_SUMMARY) != 0) return null
        if ((flags and (Notification.FLAG_ONGOING_EVENT or Notification.FLAG_FOREGROUND_SERVICE)) != 0) return null

        val extras = notification.extras ?: return null

        val source = MessageSource.fromPackage(packageName, defaultSmsPackage(context))
        if (source == MessageSource.OTHER && !includeOtherApps) return null

        val isMessage = notification.category == Notification.CATEGORY_MESSAGE || hasMessagingStyle(extras)
        // Ba'zi SMS ilovalari category qo'ymaydi: ularni matn bo'lsa qabul qilamiz.
        if (!isMessage && source != MessageSource.SMS) return null

        val content = extractContent(extras) ?: return null

        val appName = if (source == MessageSource.OTHER) appLabel(context, packageName) else source.displayName
        val spokenName = if (source == MessageSource.OTHER) appName else source.spokenName

        return IncomingMessage(
            key = sbn.key ?: "$packageName:${sbn.id}",
            packageName = packageName,
            source = source,
            appName = appName,
            spokenAppName = spokenName,
            sender = content.sender,
            groupTitle = content.groupTitle,
            text = content.text,
            postedAt = System.currentTimeMillis(),
            reply = findReplyChannel(notification, extras, source, content.sender)
        )
    }

    // ---- mazmun: yuboruvchi va matn ---------------------------------------------------------

    private fun extractContent(extras: Bundle): Content? {
        val conversationTitle = extras.getCharSequence(Notification.EXTRA_CONVERSATION_TITLE)
            ?.toString()?.trim()?.takeIf { it.isNotEmpty() }
        val title = extras.getCharSequence(Notification.EXTRA_TITLE)?.toString()?.trim().orEmpty()

        val styled = lastStyledMessage(extras)
        if (styled != null) {
            // Oxirgi xabar foydalanuvchining o'zi yozgani bo'lsa (masalan, javob yuborgandan keyin) e'lon qilinmaydi.
            if (MessageRules.isOwnMessage(styled.sender, selfName(extras))) return null
            return Content(styled.sender.orEmpty().trim(), styled.text, conversationTitle)
        }

        val text = (extras.getCharSequence(Notification.EXTRA_TEXT) ?: extras.getCharSequence(Notification.EXTRA_BIG_TEXT))
            ?.toString()?.trim().orEmpty()
        if (text.isEmpty()) return null
        return Content(title.ifBlank { UNKNOWN_SENDER }, text, conversationTitle)
    }

    @Suppress("DEPRECATION")
    private fun lastStyledMessage(extras: Bundle): StyledMessage? {
        val raw = (try {
            extras.getParcelableArray(Notification.EXTRA_MESSAGES)
        } catch (e: Exception) {
            null
        }) ?: return null

        for (i in raw.indices.reversed()) {
            val bundle = raw[i] as? Bundle ?: continue
            val text = bundle.getCharSequence(EXTRA_KEY_TEXT)?.toString()?.trim().orEmpty()
            if (text.isEmpty()) continue
            return StyledMessage(bundle.getCharSequence(EXTRA_KEY_SENDER)?.toString()?.trim(), text)
        }
        return null
    }

    @Suppress("DEPRECATION")
    private fun selfName(extras: Bundle): String? {
        val display = extras.getCharSequence(Notification.EXTRA_SELF_DISPLAY_NAME)?.toString()?.trim()
        if (!display.isNullOrEmpty()) return display
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            val person = try {
                extras.getParcelable<Person>(Notification.EXTRA_MESSAGING_PERSON)
            } catch (e: Exception) {
                null
            }
            val name = person?.name?.toString()?.trim()
            if (!name.isNullOrEmpty()) return name
        }
        return null
    }

    private fun hasMessagingStyle(extras: Bundle): Boolean =
        extras.getString(Notification.EXTRA_TEMPLATE)?.endsWith("MessagingStyle") == true

    // ---- javob yo'li ---------------------------------------------------------------------------

    private fun findReplyChannel(
        notification: Notification,
        extras: Bundle,
        source: MessageSource,
        sender: String
    ): ReplyChannel {
        findRemoteInputReply(notification)?.let { return it }

        if (source == MessageSource.SMS) {
            val number = phoneNumberFor(extras, sender)
            if (number != null) return ReplyChannel.SmsReply(number)
        }
        return ReplyChannel.None
    }

    @Suppress("DEPRECATION")
    private fun findRemoteInputReply(notification: Notification): ReplyChannel.RemoteInputReply? {
        val candidates = ArrayList<Notification.Action>()
        notification.actions?.let { candidates.addAll(it) }
        try {
            candidates.addAll(Notification.WearableExtender(notification).actions)
        } catch (e: Exception) {
            // wearable kengaytmasi yo'q
        }

        var fallback: ReplyChannel.RemoteInputReply? = null
        for (action in candidates) {
            val inputs = action.remoteInputs ?: continue
            val freeForm = inputs.firstOrNull { it.allowFreeFormInput } ?: continue
            if (action.actionIntent == null) continue
            val reply = ReplyChannel.RemoteInputReply(action, freeForm)
            if (isReplyAction(action)) return reply
            if (fallback == null) fallback = reply
        }
        return fallback
    }

    private fun isReplyAction(action: Notification.Action): Boolean {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P &&
            action.semanticAction == Notification.Action.SEMANTIC_ACTION_REPLY
        ) return true
        val title = action.title?.toString()?.lowercase().orEmpty()
        return REPLY_TITLES.any { title.contains(it) }
    }

    private val REPLY_TITLES = listOf("reply", "javob", "ответ", "answer")

    /** Yuboruvchi nomi raqam bo'lsa yoki bildirishnomada tel: manzili bo'lsa, shu raqamni qaytaradi. */
    @Suppress("DEPRECATION", "UNCHECKED_CAST")
    private fun phoneNumberFor(extras: Bundle, sender: String): String? {
        PhoneNumbers.normalize(sender)?.let { return it }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            val people = try {
                extras.getParcelableArrayList<Person>(Notification.EXTRA_PEOPLE_LIST)
            } catch (e: Exception) {
                null
            }
            if (people != null) {
                for (person in people) {
                    val number = PhoneNumbers.normalize(person.uri)
                    if (number != null) return number
                }
            }
        }
        return null
    }

    // ---- yordamchilar ----------------------------------------------------------------------------

    private fun defaultSmsPackage(context: Context): String? = try {
        Telephony.Sms.getDefaultSmsPackage(context)
    } catch (e: Exception) {
        null
    }

    @Suppress("DEPRECATION")
    private fun appLabel(context: Context, packageName: String): String = try {
        val pm = context.packageManager
        pm.getApplicationLabel(pm.getApplicationInfo(packageName, 0)).toString()
    } catch (e: Exception) {
        packageName.substringAfterLast('.')
    }
}
