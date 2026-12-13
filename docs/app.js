const micBtn = document.getElementById("micBtn");
const sendBtn = document.getElementById("sendBtn");
const textInput = document.getElementById("textInput");
const langSelect = document.getElementById("langSelect");
const statusEl = document.getElementById("status");
const orbEl = document.getElementById("orb");
const logEl = document.getElementById("log");

const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
let recognition = null;
let active = false;
let speaking = false;
let lastSentText = "";
let lastSentTime = 0;

const sttLangMap = {
  uz: "uz-UZ",
  ru: "ru-RU",
  en: "en-GB",
  tr: "tr-TR",
};

function addLog(who, text, url = "") {
  if (!logEl) return;
  const div = document.createElement("div");
  div.className = "msg";
  div.textContent = `${who}: ${text}`;
  if (url) {
    const link = document.createElement("a");
    link.href = url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = " [Havolani ochish]";
    link.style.color = "#00d8ff";
    div.appendChild(link);
  }
  logEl.prepend(div);
}

function safeStartRecognition() {
  if (!recognition || !active || speaking) return;
  try {
    recognition.start();
  } catch (_) {}
}

function safeStopRecognition() {
  if (!recognition) return;
  try {
    recognition.stop();
  } catch (_) {}
}

async function sendText(text) {
  const clean = (text || "").trim();
  if (!clean) return;

  const now = Date.now();
  if (clean.toLowerCase() === lastSentText.toLowerCase() && now - lastSentTime < 2000) {
    return;
  }
  lastSentText = clean;
  lastSentTime = now;

  addLog("Siz", clean);
  if (statusEl) statusEl.textContent = "Bajarilmoqda...";
  safeStopRecognition();

  try {
    const res = await fetch("https://jarvis-app-7mc2.onrender.com/api/command", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: clean, lang: langSelect ? langSelect.value : "auto" }),
    });
    if (!res.ok) {
      throw new Error(`HTTP ${res.status}`);
    }
    const data = await res.json();
    const openUrl = data.action && data.action.type === "open_url" && data.action.url ? data.action.url : "";
    addLog("JARVIS", data.reply || "Javob qaytdi", openUrl);

    if (openUrl) {
      const win = window.open(openUrl, "_blank");
      if (!win && statusEl) {
        statusEl.textContent = "Oyna bloklandi — havolani bosing";
      }
    }

    if (data.audio_url) {
      speaking = true;
      if (statusEl) statusEl.textContent = "JARVIS gapirmoqda...";
      const audio = new Audio(data.audio_url);
      audio.onended = () => {
        speaking = false;
        if (statusEl) statusEl.textContent = active ? "Eshitmoqdaman..." : "Tayyor";
        safeStartRecognition();
      };
      audio.onerror = () => {
        speaking = false;
        if (statusEl) statusEl.textContent = active ? "Eshitmoqdaman..." : "Tayyor";
        safeStartRecognition();
      };
      await audio.play().catch(() => {
        speaking = false;
        if (statusEl) statusEl.textContent = active ? "Eshitmoqdaman..." : "Tayyor";
        safeStartRecognition();
      });
    } else if (statusEl) {
      statusEl.textContent = active ? "Eshitmoqdaman..." : "Tayyor";
      safeStartRecognition();
    }
  } catch (err) {
    addLog("Tizim", `Xato: ${err.message || "Serverga ulanib bo'lmadi"}`);
    if (statusEl) statusEl.textContent = "Server ishlamayapti yoki xato yuz berdi";
    safeStartRecognition();
  }
}

if (SpeechRecognition) {
  recognition = new SpeechRecognition();
  recognition.continuous = false;
  recognition.interimResults = false;
  recognition.maxAlternatives = 1;

  recognition.onresult = (event) => {
    if (speaking) return;
    const result = event.results[event.results.length - 1];
    const transcript = (result[0].transcript || "").trim();
    if (transcript.length < 2) return;
    sendText(transcript);
  };

  recognition.onend = () => {
    if (active && !speaking) {
      setTimeout(safeStartRecognition, 250);
    }
  };

  recognition.onerror = (e) => {
    if (statusEl) statusEl.textContent = `Mikrofon xatosi: ${e.error || "ruxsat kerak"}`;
    if (active && !speaking) {
      setTimeout(safeStartRecognition, 500);
    }
  };
} else if (statusEl) {
  statusEl.textContent = "Brauzer ovoz tanishni qo'llamaydi (Chrome/Edge ishlating).";
}

if (micBtn) {
  micBtn.onclick = () => {
    if (!recognition) {
      if (statusEl) statusEl.textContent = "SpeechRecognition topilmadi";
      return;
    }
    active = !active;
    if (active) {
      const chosen = langSelect ? langSelect.value : "auto";
      recognition.lang = sttLangMap[chosen] || "uz-UZ";
      if (orbEl) orbEl.classList.add("listening");
      micBtn.textContent = "To'xtatish";
      if (statusEl) statusEl.textContent = "Eshitmoqdaman...";
      safeStartRecognition();
    } else {
      if (orbEl) orbEl.classList.remove("listening");
      micBtn.textContent = "Mikrofon";
      if (statusEl) statusEl.textContent = "To'xtatilgan";
      safeStopRecognition();
    }
  };
}

if (sendBtn && textInput) {
  sendBtn.onclick = () => {
    sendText(textInput.value);
    textInput.value = "";
  };

  textInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      sendText(textInput.value);
      textInput.value = "";
    }
  });
}