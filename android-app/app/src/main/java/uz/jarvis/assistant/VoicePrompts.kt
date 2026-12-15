package uz.jarvis.assistant

/**
 * J.A.R.V.I.S ning tanlangan tilda aytadigan jumlalari (TextToSpeech uchun).
 * Android'ga bog'liq emas.
 */
object VoicePrompts {

    private const val MAX_SPOKEN_CHARS = 300

    private fun pick(l: AppLanguage, uz: String, en: String, ru: String, tr: String): String = when (l) {
        AppLanguage.UZBEK -> uz
        AppLanguage.ENGLISH -> en
        AppLanguage.RUSSIAN -> ru
        AppLanguage.TURKISH -> tr
    }

    /** Uzun xabarni haydovchiga to'liq o'qimaymiz. */
    fun limitForSpeech(text: String): String {
        val clean = text.replace(Regex("\\s+"), " ").trim()
        if (clean.length <= MAX_SPOKEN_CHARS) return clean
        return clean.substring(0, MAX_SPOKEN_CHARS).trimEnd() + "..."
    }

    /** "+998901234567" -> "+ 9 9 8 9 0 1 ..." (raqamlarni birma-bir o'qish uchun). */
    fun spellNumber(number: String): String =
        number.filter { it.isDigit() || it == '+' }.toCharArray().joinToString(" ")

    // ---- qo'ng'iroq ------------------------------------------------------------------------------

    fun incomingCall(l: AppLanguage, name: String?, number: String?): String {
        val who = when {
            !name.isNullOrBlank() -> name
            !number.isNullOrBlank() -> spellNumber(number)
            else -> null
        }
        return if (who == null) pick(
            l,
            "Kiruvchi qo'ng'iroq. Raqam noma'lum. Qabul qilaymi yoki rad etaymi?",
            "Incoming call. The number is unknown. Accept or reject?",
            "Входящий звонок. Номер неизвестен. Принять или отклонить?",
            "Gelen arama. Numara bilinmiyor. Kabul edeyim mi, reddedeyim mi?"
        ) else pick(
            l,
            "$who qo'ng'iroq qilyapti. Qabul qilaymi yoki rad etaymi?",
            "$who is calling. Accept or reject?",
            "Звонит $who. Принять или отклонить?",
            "$who arıyor. Kabul edeyim mi, reddedeyim mi?"
        )
    }

    fun callAccepted(l: AppLanguage) = pick(l, "Qo'ng'iroq qabul qilindi.", "Call accepted.", "Звонок принят.", "Arama kabul edildi.")
    fun callRejected(l: AppLanguage) = pick(l, "Qo'ng'iroq rad etildi.", "Call rejected.", "Звонок отклонён.", "Arama reddedildi.")
    fun callNoLongerRinging(l: AppLanguage) = pick(
        l, "Qo'ng'iroq endi jiringlamayapti.", "The call is no longer ringing.",
        "Звонок уже не звонит.", "Arama artık çalmıyor."
    )
    fun callNeedsPermission(l: AppLanguage) = pick(
        l,
        "Qo'ng'iroqni boshqarish uchun telefon ruxsati kerak. Sozlamalarda yoqing.",
        "Call control needs the phone permission. Please enable it in settings.",
        "Для управления звонками нужно разрешение телефона. Включите его в настройках.",
        "Aramayı yönetmek için telefon izni gerekli. Lütfen ayarlardan açın."
    )
    fun callUnsupported(l: AppLanguage) = pick(
        l, "Bu Android versiyasida bu amal qo'llab-quvvatlanmaydi.", "This action is not supported on this Android version.",
        "Это действие не поддерживается в этой версии Android.", "Bu işlem bu Android sürümünde desteklenmiyor."
    )
    fun callFailed(l: AppLanguage) = pick(
        l, "Qo'ng'iroqni boshqarib bo'lmadi.", "I could not control the call.",
        "Не удалось управлять звонком.", "Aramayı yönetemedim."
    )

    // ---- xabarlar --------------------------------------------------------------------------------

    fun newMessage(l: AppLanguage, sender: String): String = pick(
        l,
        "$sender dan yangi xabar. O'qiymanmi, javob yozamanmi yoki o'tkazib yuboraymi?",
        "New message from $sender. Read it, reply, or skip?",
        "Новое сообщение от $sender. Прочитать, ответить или пропустить?",
        "$sender kişisinden yeni mesaj. Okuyayım mı, cevap yazayım mı, yoksa geçeyim mi?"
    )

    fun messageBody(l: AppLanguage, sender: String, text: String): String {
        val body = limitForSpeech(text)
        return pick(l, "$sender yozdi: $body", "$sender says: $body", "$sender пишет: $body", "$sender yazdı: $body")
    }

    fun askDictation(l: AppLanguage) = pick(
        l, "Javobingizni ayting.", "Say your reply.", "Продиктуйте ответ.", "Cevabınızı söyleyin."
    )

    fun confirmReply(l: AppLanguage, recipient: String, text: String): String {
        val body = limitForSpeech(text)
        return pick(
            l,
            "$recipient ga yuboraman: $body. Tasdiqlaysizmi? Ha yoki yo'q deng.",
            "Sending to $recipient: $body. Confirm? Say yes or no.",
            "Отправляю $recipient: $body. Подтверждаете? Скажите да или нет.",
            "$recipient kişisine gönderiyorum: $body. Onaylıyor musunuz? Evet ya da hayır deyin."
        )
    }

    fun replySent(l: AppLanguage) = pick(l, "Javob yuborildi.", "Reply sent.", "Ответ отправлен.", "Cevap gönderildi.")
    fun replyFailed(l: AppLanguage) = pick(
        l, "Javobni yuborib bo'lmadi.", "I could not send the reply.",
        "Не удалось отправить ответ.", "Cevabı gönderemedim."
    )
    fun cancelled(l: AppLanguage) = pick(l, "Bekor qilindi.", "Cancelled.", "Отменено.", "İptal edildi.")
    fun expired(l: AppLanguage) = pick(
        l, "Tasdiq vaqti o'tdi. Hech narsa yuborilmadi.", "Confirmation timed out. Nothing was sent.",
        "Время подтверждения истекло. Ничего не отправлено.", "Onay süresi doldu. Hiçbir şey gönderilmedi."
    )
    fun nothingToConfirm(l: AppLanguage) = pick(
        l, "Tasdiqlanadigan amal yo'q.", "There is nothing to confirm.",
        "Нечего подтверждать.", "Onaylanacak bir işlem yok."
    )
    fun notUnderstood(l: AppLanguage) = pick(
        l, "Tushunmadim. Qaytaring.", "I did not catch that. Please repeat.",
        "Не понял. Повторите.", "Anlamadım. Lütfen tekrarlayın."
    )
    fun noDictation(l: AppLanguage) = pick(
        l, "Javob eshitilmadi. Hech narsa yuborilmadi.", "I did not hear a reply. Nothing was sent.",
        "Ответ не услышан. Ничего не отправлено.", "Cevap duyulmadı. Hiçbir şey gönderilmedi."
    )
    fun voiceLanguageMissing(l: AppLanguage) = pick(
        l,
        "Bu til uchun ovoz o'rnatilmagan. Telefon sozlamalaridan ovoz ma'lumotini yuklang.",
        "No voice is installed for this language. Please download the voice data in phone settings.",
        "Для этого языка не установлен голос. Загрузите голосовые данные в настройках телефона.",
        "Bu dil için ses yüklü değil. Lütfen telefon ayarlarından ses verisini indirin."
    )
}
