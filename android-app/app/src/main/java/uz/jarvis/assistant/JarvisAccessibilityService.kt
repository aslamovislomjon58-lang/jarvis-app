package uz.jarvis.assistant

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.content.ClipData
import android.content.ClipboardManager
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.graphics.Path
import android.graphics.Rect
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import java.util.ArrayDeque

/**
 * Ekrandagi elementlarni topish, bosish va matn kiritish uchun "qo'l".
 *
 * Bu xizmat o'zi hech qachon biror narsa boshlamaydi: uni faqat [ActionExecutor] chaqiradi, u esa
 * faqat tasdiqlangan [ApprovedPlan] ni bajaradi. Ekran mazmuni saqlanmaydi, log qilinmaydi va
 * tarmoqqa yuborilmaydi (onAccessibilityEvent ataylab bo'sh). Parol maydonlari hech qachon o'qilmaydi.
 */
class JarvisAccessibilityService : AccessibilityService() {

    companion object {
        @Volatile
        var instance: JarvisAccessibilityService? = null
            private set

        private const val MAX_NODES = 4000

        /** Foydalanuvchi Sozlamalar > Maxsus imkoniyatlarda xizmatni yoqqanmi. */
        fun isEnabled(context: Context): Boolean {
            val enabled = Settings.Secure.getString(
                context.contentResolver, Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES
            ) ?: return false
            val me = ComponentName(context, JarvisAccessibilityService::class.java)
            return enabled.split(':').any { ComponentName.unflattenFromString(it) == me }
        }
    }

    override fun onServiceConnected() {
        super.onServiceConnected()
        instance = this
    }

    override fun onUnbind(intent: Intent?): Boolean {
        instance = null
        return super.onUnbind(intent)
    }

    override fun onDestroy() {
        instance = null
        super.onDestroy()
    }

    // Ataylab bo'sh: ekran voqealari yig'ilmaydi.
    override fun onAccessibilityEvent(event: AccessibilityEvent?) {}

    override fun onInterrupt() {}

    // ---- holat ---------------------------------------------------------------------------

    fun activePackage(): String? = rootInActiveWindow?.packageName?.toString()

    /** J.A.R.V.I.S o'z oynasi ochiq bo'lsa, o'z tugmalarimizni bosib yubormaslik uchun true. */
    fun isOwnAppInFront(): Boolean = activePackage() == packageName

    fun press(key: String): Boolean = when (key) {
        "back" -> performGlobalAction(GLOBAL_ACTION_BACK)
        "home" -> performGlobalAction(GLOBAL_ACTION_HOME)
        "recents" -> performGlobalAction(GLOBAL_ACTION_RECENTS)
        else -> false
    }

    // ---- qidirish --------------------------------------------------------------------------

    private fun walk(root: AccessibilityNodeInfo, visit: (AccessibilityNodeInfo) -> Unit) {
        val stack = ArrayDeque<AccessibilityNodeInfo>()
        stack.addLast(root)
        var count = 0
        while (count < MAX_NODES) {
            val node = stack.pollLast() ?: break
            count++
            visit(node)
            for (i in node.childCount - 1 downTo 0) {
                node.getChild(i)?.let { stack.addLast(it) }
            }
        }
    }

    /**
     * Matni yoki content-description'i so'ralgan matnlardan birini o'z ichiga olgan eng yaxshi tugmani topadi.
     * Aniq moslik > qisman moslik; bosiladigan element afzal. Yozish maydonlari va parol maydonlari o'tkazib yuboriladi.
     */
    fun findNodeByTexts(queries: List<String>): AccessibilityNodeInfo? {
        val root = rootInActiveWindow ?: return null
        val wanted = queries.map { it.trim().lowercase() }.filter { it.isNotEmpty() }
        if (wanted.isEmpty()) return null
        var best: AccessibilityNodeInfo? = null
        var bestScore = 0
        walk(root) { node ->
            if (!node.isVisibleToUser || node.isEditable || node.isPassword) return@walk
            val labels = listOf(node.text, node.contentDescription).mapNotNull { it?.toString()?.trim()?.lowercase() }
            var score = 0
            for (label in labels) {
                for (q in wanted) {
                    if (label == q) score = maxOf(score, 3) else if (label.contains(q)) score = maxOf(score, 1)
                }
            }
            if (score > 0) {
                if (node.isClickable) score += 1
                if (score > bestScore) {
                    best = node
                    bestScore = score
                }
            }
        }
        return best
    }

    /** Yozish maydoni: `target` berilsa hint/matn/id bo'yicha, bo'lmasa fokuslangan yoki birinchi maydon. */
    fun findEditable(target: String): AccessibilityNodeInfo? {
        val root = rootInActiveWindow ?: return null
        val hint = target.trim().lowercase()
        var best: AccessibilityNodeInfo? = null
        var bestScore = -1
        walk(root) { node ->
            if (!node.isEditable || !node.isVisibleToUser) return@walk
            var score = if (node.isFocused) 2 else 1
            if (hint.isNotEmpty()) {
                val hay = listOf(node.hintText, node.contentDescription, node.viewIdResourceName)
                    .joinToString(" ") { it?.toString() ?: "" }.lowercase()
                score = if (hay.contains(hint)) score + 5 else -1
            }
            if (score > bestScore) {
                best = node
                bestScore = score
            }
        }
        return best
    }

    // ---- amallar -----------------------------------------------------------------------------

    fun clickNode(node: AccessibilityNodeInfo): Boolean {
        var cur: AccessibilityNodeInfo? = node
        var depth = 0
        while (cur != null && depth < 8) {
            if (cur.isClickable && cur.isEnabled) {
                if (cur.performAction(AccessibilityNodeInfo.ACTION_CLICK)) return true
                break
            }
            cur = cur.parent
            depth++
        }
        // Zaxira: elementning markaziga barmoq bilan bosish
        val r = Rect()
        node.getBoundsInScreen(r)
        if (r.isEmpty) return false
        return tap(r.centerX().toFloat(), r.centerY().toFloat())
    }

    fun tap(x: Float, y: Float): Boolean {
        val path = Path().apply { moveTo(x, y) }
        val gesture = GestureDescription.Builder()
            .addStroke(GestureDescription.StrokeDescription(path, 0, 60))
            .build()
        return dispatchGesture(gesture, null, null)
    }

    fun setText(node: AccessibilityNodeInfo, text: String): Boolean {
        if (node.isPassword) return false
        node.performAction(AccessibilityNodeInfo.ACTION_FOCUS)
        val args = Bundle().apply {
            putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text)
        }
        if (node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args)) return true
        // Zaxira: ba'zi maydonlar SET_TEXT'ni qabul qilmaydi, u holda vaqtincha buferdan qo'yamiz
        val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
        cm.setPrimaryClip(ClipData.newPlainText("jarvis", text))
        node.performAction(AccessibilityNodeInfo.ACTION_FOCUS)
        val pasted = node.performAction(AccessibilityNodeInfo.ACTION_PASTE)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) cm.clearPrimaryClip()
        return pasted
    }

    fun scroll(forward: Boolean): Boolean {
        val root = rootInActiveWindow ?: return false
        var target: AccessibilityNodeInfo? = null
        walk(root) { node ->
            if (target == null && node.isScrollable && node.isVisibleToUser) target = node
        }
        val action = if (forward) AccessibilityNodeInfo.ACTION_SCROLL_FORWARD
        else AccessibilityNodeInfo.ACTION_SCROLL_BACKWARD
        return target?.performAction(action) ?: false
    }
}
