package uz.jarvis.assistant

import android.Manifest
import android.content.Context
import android.net.Uri
import android.provider.ContactsContract

/**
 * Raqam bo'yicha kontakt ismini topadi.
 *
 * Faqat READ_CONTACTS ruxsati berilgan bo'lsa va faqat kiruvchi qo'ng'iroq raqami uchun ishlaydi.
 * Kontaktlar ro'yxati o'qilmaydi, topilgan ism saqlanmaydi va hech qayerga yuborilmaydi.
 * Ruxsat bo'lmasa null qaytaradi (J.A.R.V.I.S raqamni aytadi).
 */
object ContactNames {

    /** Ma'lumotlar bazasiga murojaat qiladi: asosiy oqimdan chaqirmang. */
    fun lookup(context: Context, number: String?): String? {
        if (number.isNullOrBlank()) return null
        if (!PermissionHelper.isGranted(context, Manifest.permission.READ_CONTACTS)) return null
        return try {
            val uri = Uri.withAppendedPath(ContactsContract.PhoneLookup.CONTENT_FILTER_URI, Uri.encode(number))
            context.contentResolver
                .query(uri, arrayOf(ContactsContract.PhoneLookup.DISPLAY_NAME), null, null, null)
                ?.use { cursor ->
                    if (cursor.moveToFirst()) cursor.getString(0)?.trim()?.takeIf { it.isNotEmpty() } else null
                }
        } catch (e: Exception) {
            null
        }
    }
}
