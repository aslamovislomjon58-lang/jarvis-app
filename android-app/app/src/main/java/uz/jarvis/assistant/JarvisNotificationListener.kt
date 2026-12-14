package uz.jarvis.assistant
import uz.jarvis.assistant.PermissionHelper

import android.content.ComponentName
import android.os.Build
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification

/**
 * Yangi xabar bildirishnomalarini ushlaydi va haydovchi rejimiga uzatadi.
 *
 * Maxfiylik qoidalari:
 *  - Notification Access berilmagan bo'lsa tizim bu xizmatni umuman ulamaydi; berilgan bo'lsa ham
 *    har bir bildirishnomada ruxsat qayta tekshiriladi.
 *  - Haydovchi rejimi (DriverModeService) yoqilmagan bo'lsa, bildirishnoma o'qilmaydi ham.
 *  - Faqat yangi kelgan bildirishnomalar ko'riladi: avval kelgan bildirishnomalar ro'yxati (getActiveNotifications) o'qilmaydi.
 *  - Hech narsa diskka yozilmaydi va internetga yuborilmaydi.
 */
class JarvisNotificationListener : NotificationListenerService() {

    /** Bir xil bildirishnoma yangilanganda (WhatsApp/Telegram) xabarni ikki marta e'lon qilmaslik uchun. */
    private val seen = object : LinkedHashMap<String, Int>(16, 0.75f, true) {
        override fun removeEldestEntry(eldest: MutableMap.MutableEntry<String, Int>?): Boolean =
            size > MAX_SEEN
    }

    override fun onNotificationPosted(sbn: StatusBarNotification?) {
        if (sbn == null) return

        val driver = DriverModeService.instance ?: return
        if (!PermissionHelper.isNotificationAccessGranted(this)) return

        val message = (try {
            MessageNotificationParser.parse(this, sbn, VoiceSettings.includeOtherApps(this))
        } catch (e: Exception) {
            null
        }) ?: return

        if (ReplySender.isEchoOfRecentReply(message.packageName, message.text)) return

        val fingerprint = (message.sender + "|" + message.text).hashCode()
        if (seen[message.key] == fingerprint) return
        seen[message.key] = fingerprint

        driver.enqueue(message)
    }

    override fun onNotificationRemoved(sbn: StatusBarNotification?) {
        val key = sbn?.key ?: return
        DriverModeService.instance?.onNotificationRemoved(key)
    }

    override fun onListenerDisconnected() {
        super.onListenerDisconnected()
        // Tizim xizmatni uzib qo'ysa, qayta ulanishni so'raymiz (ruxsat hali berilgan bo'lsa).
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N &&
            PermissionHelper.isNotificationAccessGranted(this)
        ) {
            requestRebind(ComponentName(this, JarvisNotificationListener::class.java))
        }
    }

    private companion object {
        const val MAX_SEEN = 64
    }
}
