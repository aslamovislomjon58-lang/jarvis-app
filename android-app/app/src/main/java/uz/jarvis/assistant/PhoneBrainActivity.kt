package uz.jarvis.assistant

import android.graphics.Color
import android.graphics.Typeface
import android.view.ViewGroup
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.os.Bundle
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity

/**
 * "Telefon miyasi" 1-bosqich ekrani.
 *
 *  1) J.A.R.V.I.S ruxsatlari holati. Ruxsat faqat foydalanuvchi tugmani bosib, tushuntirishni o'qib, tasdiqlagandan keyin so'raladi.
 *  2) O'rnatilgan ilovalar (SMS, qo'ng'iroq, Telegram, WhatsApp, Instagram). Skanerlash faqat tugma bosilganda ishlaydi.
 *
 * Ekran ochilganda hech qanday ma'lumot o'qilmaydi va hech narsa internetga yuborilmaydi.
 */
class PhoneBrainActivity : AppCompatActivity() {

    private lateinit var content: LinearLayout
    private var lastScan: List<CategoryResult>? = null

    private val permissionLauncher =
        registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { grants ->
            PermissionHelper.markAsked(this, grants.keys)
            render()
        }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        title = "Telefon miyasi"
        supportActionBar?.setDisplayHomeAsUpEnabled(true)

        content = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(16), dp(8), dp(16), dp(32))
        }
        val scroll = ScrollView(this)
        scroll.addView(
            content,
            ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)
        )
        setContentView(scroll)
    }

    override fun onResume() {
        super.onResume()
        // Foydalanuvchi sozlamalardan qaytganda holat yangilanadi (ma'lumot o'qilmaydi, faqat holat tekshiriladi).
        render()
    }

    override fun onSupportNavigateUp(): Boolean {
        finish()
        return true
    }

    // ---- ekranni qurish ---------------------------------------------------------------------------

    private fun render() {
        content.removeAllViews()

        addText("Maxfiylik", 18f, bold = true, topDp = 12)
        addText(
            "J.A.R.V.I.S ruxsatsiz hech qanday shaxsiy ma'lumotni o'qimaydi. " +
                "SMS matnlari, kontaktlar va qo'ng'iroq tarixi bu bosqichda umuman o'qilmaydi. " +
                "Pastdagi ma'lumotlar faqat shu telefonda ko'rsatiladi va internetga yuborilmaydi.",
            14f
        )

        addText("1. J.A.R.V.I.S ruxsatlari", 18f, bold = true, topDp = 24)
        for (info in PermissionHelper.snapshot(this)) addPermissionRow(info)
        addAccessibilityRow()

        addText("2. O'rnatilgan ilovalar", 18f, bold = true, topDp = 24)
        addText(
            "Tugma bosilganda faqat ilovalarning nomi, versiyasi, yoqilganligi va ruxsat holati tekshiriladi. " +
                "Ilovalar ichidagi ma'lumotlarga tegilmaydi.",
            14f
        )
        addButton("Ilovalarni skanerlash") { runScan() }
        lastScan?.let { addScanResults(it) }
    }

    private fun addPermissionRow(info: PermInfo) {
        addText(info.spec.title, 16f, bold = true, topDp = 14)
        when (info.state) {
            PermState.GRANTED ->
                addText("✓ Berilgan", 14f, color = COLOR_OK)
            PermState.CAN_ASK ->
                addText("✗ Berilmagan", 14f, color = COLOR_BAD)
            PermState.NEEDS_SETTINGS ->
                addText("✗ Rad etilgan. Faqat tizim sozlamalaridan yoqish mumkin", 14f, color = COLOR_WARN)
        }
        addText(info.spec.reason, 13f)
        when (info.state) {
            PermState.GRANTED -> Unit
            PermState.CAN_ASK -> addButton("Ruxsat so'rash") { confirmAndRequest(info.spec) }
            PermState.NEEDS_SETTINGS -> addButton("Sozlamalarni ochish") { PermissionHelper.openAppSettings(this) }
        }
    }

    private fun addAccessibilityRow() {
        val enabled = JarvisAccessibilityService.isEnabled(this)
        addText("Accessibility xizmati", 16f, bold = true, topDp = 14)
        if (enabled) {
            addText("✓ Yoqilgan", 14f, color = COLOR_OK)
        } else {
            addText("✗ O'chiq. Uni faqat siz o'zingiz tizim sozlamalarida yoqasiz", 14f, color = COLOR_BAD)
        }
        addText(
            "Boshqa ilovalarda tugmalarni bosish uchun kerak. Faqat siz tasdiqlagan reja bajarilayotganda ishlatiladi.",
            13f
        )
        if (!enabled) addButton("Accessibility sozlamalarini ochish") { PermissionHelper.openAccessibilitySettings(this) }
    }

    private fun addScanResults(results: List<CategoryResult>) {
        val foundCount = results.count { it.installed }
        addText("Natija: ${results.size} turkumdan $foundCount tasi topildi", 15f, bold = true, topDp = 16)
        for (result in results) {
            addText(result.category.title, 16f, bold = true, topDp = 14)
            if (!result.installed) {
                addText("✗ Topilmadi", 14f, color = COLOR_BAD)
                continue
            }
            for (app in result.apps) addAppCard(app)
        }
    }

    private fun addAppCard(app: DetectedApp) {
        addText("${app.label}  (${app.packageName})", 14f, bold = true, topDp = 8)
        addText("Versiya: ${app.versionName}", 13f)

        val flags = mutableListOf<String>()
        if (app.isSystemDefault) flags.add("Tizimning standart ilovasi")
        flags.add(if (app.enabled) "Yoqilgan" else "O'chirilgan")
        flags.add(if (app.launchable) "Ochish mumkin" else "Bosh ekranda yo'q")
        addText(flags.joinToString("  •  "), 13f, color = if (app.enabled) COLOR_OK else COLOR_BAD)

        if (app.permissions.isEmpty()) {
            addText("Ruxsatlar: bu ilova kuzatilayotgan ruxsatlarni so'ramaydi", 13f)
        } else {
            val text = app.permissions.joinToString(", ") { "${it.shortName} ${if (it.granted) "✓" else "✗"}" }
            addText("Ruxsatlar: $text", 13f)
        }
        addButton("Ilova sozlamalari") { PermissionHelper.openAppSettings(this, app.packageName) }
    }

    // ---- harakatlar --------------------------------------------------------------------------------

    private fun confirmAndRequest(spec: PermSpec) {
        AlertDialog.Builder(this)
            .setTitle(spec.title)
            .setMessage(spec.reason)
            .setPositiveButton("Ruxsat so'rash") { _, _ ->
                permissionLauncher.launch(arrayOf(spec.permission))
            }
            .setNegativeButton("Bekor qilish", null)
            .show()
    }

    private fun runScan() {
        lastScan = InstalledAppsScanner(this).scan()
        render()
    }

    // ---- kichik yordamchilar ----------------------------------------------------------------------

    private fun addText(
        value: String,
        sizeSp: Float,
        bold: Boolean = false,
        color: Int? = null,
        topDp: Int = 4
    ) {
        val view = TextView(this)
        view.text = value
        view.textSize = sizeSp
        if (bold) view.setTypeface(view.typeface, Typeface.BOLD)
        if (color != null) view.setTextColor(color)
        view.setPadding(0, dp(topDp), 0, 0)
        content.addView(view)
    }

    private fun addButton(label: String, onClick: () -> Unit) {
        val button = Button(this)
        button.text = label
        button.isAllCaps = false
        button.setOnClickListener { onClick() }
        content.addView(
            button,
            LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT)
        )
    }

    private fun dp(v: Int): Int = (v * resources.displayMetrics.density).toInt()

    private companion object {
        val COLOR_OK: Int = Color.parseColor("#2E9D4F")
        val COLOR_BAD: Int = Color.parseColor("#D93025")
        val COLOR_WARN: Int = Color.parseColor("#E8890C")
    }
}
