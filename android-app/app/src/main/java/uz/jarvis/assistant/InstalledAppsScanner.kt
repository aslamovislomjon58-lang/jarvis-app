package uz.jarvis.assistant

import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.provider.Telephony
import android.telecom.TelecomManager

/** J.A.R.V.I.S "Telefon miyasi" uchun qiziq bo'lgan ilova turkumlari. */
enum class AppCategory(val title: String) {
    SMS("SMS"),
    PHONE("Qo'ng'iroq / Telefon"),
    TELEGRAM("Telegram"),
    WHATSAPP("WhatsApp"),
    INSTAGRAM("Instagram")
}

/** Boshqa ilovaning bitta ruxsati: ilova uni e'lon qilgan bo'lsa va foydalanuvchi bergan bo'lsa granted = true. */
data class AppPermission(
    val permission: String,
    val granted: Boolean
) {
    val shortName: String get() = permission.substringAfterLast('.')
}

data class DetectedApp(
    val category: AppCategory,
    val packageName: String,
    val label: String,
    val versionName: String,
    /** Ilova tizimda o'chirib qo'yilmaganmi (Sozlamalar > Ilovalar > O'chirish). */
    val enabled: Boolean,
    /** Bosh ekrandan ochiladigan launcher faoliyati bormi. */
    val launchable: Boolean,
    /** Tizimning standart SMS yoki qo'ng'iroq ilovasimi. */
    val isSystemDefault: Boolean,
    val permissions: List<AppPermission>
)

data class CategoryResult(
    val category: AppCategory,
    val apps: List<DetectedApp>
) {
    val installed: Boolean get() = apps.isNotEmpty()
}

/**
 * O'rnatilgan ilovalarni PackageManager orqali aniqlaydi.
 *
 * Faqat ilova metama'lumotlari o'qiladi (nomi, versiyasi, yoqilganligi, ruxsat holati).
 * SMS matnlari, kontaktlar, qo'ng'iroq tarixi yoki boshqa ilovalarning ichki ma'lumotlariga tegilmaydi.
 * Android 11+ da ko'rinish AndroidManifest.xml ichidagi <queries> bilan cheklangan (QUERY_ALL_PACKAGES yo'q).
 * Hech narsa internetga yuborilmaydi: natija faqat qurilmada qoladi.
 *
 * Skanerlashni faqat foydalanuvchi tugmani bosganda chaqiring.
 */
class InstalledAppsScanner(context: Context) {

    private val appContext: Context = context.applicationContext
    private val pm: PackageManager = appContext.packageManager

    fun scan(): List<CategoryResult> {
        val defaultSms = defaultSmsPackage()
        val defaultDialer = defaultDialerPackage()

        val smsCapable = resolvePackages(Intent(Intent.ACTION_SENDTO, Uri.parse("smsto:")))
        val dialCapable = resolvePackages(Intent(Intent.ACTION_DIAL, Uri.parse("tel:")))

        return listOf(
            collect(AppCategory.SMS, KNOWN_SMS, smsCapable, defaultSms, SMS_PERMISSIONS),
            collect(AppCategory.PHONE, KNOWN_PHONE, dialCapable, defaultDialer, PHONE_PERMISSIONS),
            collect(AppCategory.TELEGRAM, KNOWN_TELEGRAM, emptyList(), null, MESSENGER_PERMISSIONS),
            collect(AppCategory.WHATSAPP, KNOWN_WHATSAPP, emptyList(), null, MESSENGER_PERMISSIONS),
            collect(AppCategory.INSTAGRAM, KNOWN_INSTAGRAM, emptyList(), null, MESSENGER_PERMISSIONS)
        )
    }

    private fun collect(
        category: AppCategory,
        known: Collection<String>,
        fromIntents: Collection<String>,
        defaultPackage: String?,
        interestingPermissions: List<String>
    ): CategoryResult {
        val packages = LinkedHashSet<String>()
        if (!defaultPackage.isNullOrBlank()) packages.add(defaultPackage)
        packages.addAll(fromIntents)
        packages.addAll(known)
        packages.remove(appContext.packageName)

        val apps = packages.mapNotNull { pkg ->
            describe(category, pkg, pkg == defaultPackage, interestingPermissions)
        }
        return CategoryResult(category, apps)
    }

    @Suppress("DEPRECATION")
    private fun describe(
        category: AppCategory,
        packageName: String,
        isDefault: Boolean,
        interestingPermissions: List<String>
    ): DetectedApp? {
        val info = try {
            pm.getPackageInfo(packageName, PackageManager.GET_PERMISSIONS)
        } catch (e: PackageManager.NameNotFoundException) {
            return null
        } catch (e: Exception) {
            return null
        }
        val appInfo = info.applicationInfo ?: return null

        val declared: Set<String> = info.requestedPermissions?.toSet().orEmpty()
        val permissions = interestingPermissions
            .filter { it in declared }
            .map { AppPermission(it, pm.checkPermission(it, packageName) == PackageManager.PERMISSION_GRANTED) }

        return DetectedApp(
            category = category,
            packageName = packageName,
            label = pm.getApplicationLabel(appInfo).toString(),
            versionName = info.versionName ?: "?",
            enabled = appInfo.enabled,
            launchable = pm.getLaunchIntentForPackage(packageName) != null,
            isSystemDefault = isDefault,
            permissions = permissions
        )
    }

    @Suppress("DEPRECATION")
    private fun resolvePackages(intent: Intent): List<String> = try {
        pm.queryIntentActivities(intent, 0).mapNotNull { it.activityInfo?.packageName }
    } catch (e: Exception) {
        emptyList()
    }

    private fun defaultSmsPackage(): String? = try {
        Telephony.Sms.getDefaultSmsPackage(appContext)
    } catch (e: Exception) {
        null
    }

    private fun defaultDialerPackage(): String? {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M) return null
        return try {
            (appContext.getSystemService(Context.TELECOM_SERVICE) as? TelecomManager)?.defaultDialerPackage
        } catch (e: Exception) {
            null
        }
    }

    private companion object {
        val KNOWN_SMS = listOf(
            "com.google.android.apps.messaging",
            "com.samsung.android.messaging",
            "com.android.mms"
        )
        val KNOWN_PHONE = listOf(
            "com.google.android.dialer",
            "com.samsung.android.dialer",
            "com.android.dialer"
        )
        val KNOWN_TELEGRAM = listOf(
            "org.telegram.messenger",
            "org.telegram.messenger.web",
            "org.telegram.plus",
            "org.thunderdog.challegram"
        )
        val KNOWN_WHATSAPP = listOf(
            "com.whatsapp",
            "com.whatsapp.w4b"
        )
        val KNOWN_INSTAGRAM = listOf(
            "com.instagram.android",
            "com.instagram.lite"
        )

        val SMS_PERMISSIONS = listOf(
            "android.permission.SEND_SMS",
            "android.permission.READ_SMS",
            "android.permission.RECEIVE_SMS",
            "android.permission.READ_CONTACTS"
        )
        val PHONE_PERMISSIONS = listOf(
            "android.permission.CALL_PHONE",
            "android.permission.READ_PHONE_STATE",
            "android.permission.READ_CALL_LOG",
            "android.permission.READ_CONTACTS"
        )
        val MESSENGER_PERMISSIONS = listOf(
            "android.permission.RECORD_AUDIO",
            "android.permission.CAMERA",
            "android.permission.READ_CONTACTS",
            "android.permission.POST_NOTIFICATIONS"
        )
    }
}
