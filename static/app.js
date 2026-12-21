(() => {
  const HISTORY_KEY = "tiktok_mp3_history";
  const MAX_HISTORY = 5;

  const form = document.getElementById("convert-form");
  const urlInput = document.getElementById("url-input");
  const pasteBtn = document.getElementById("paste-btn");
  const clearBtn = document.getElementById("clear-btn");
  const fetchBtn = document.getElementById("fetch-btn");
  const directConvertBtn = document.getElementById("direct-convert-btn");
  const downloadMp3Btn = document.getElementById("download-mp3-btn");
  const resetBtn = document.getElementById("reset-btn");
  const themeToggle = document.getElementById("theme-toggle");

  const statusArea = document.getElementById("status-area");
  const statusText = document.getElementById("status-text");
  const errorBox = document.getElementById("error-box");
  const errorText = document.getElementById("error-text");
  const successBox = document.getElementById("success-box");
  const successText = document.getElementById("success-text");

  const previewBox = document.getElementById("preview-box");
  const previewThumb = document.getElementById("preview-thumb");
  const previewDuration = document.getElementById("preview-duration");
  const previewTitle = document.getElementById("preview-title");
  const previewMeta = document.getElementById("preview-meta");

  const historySection = document.getElementById("history-section");
  const historyList = document.getElementById("history-list");
  const clearHistoryBtn = document.getElementById("clear-history-btn");

  let currentVideo = null;
  let busy = false;

  function getSelectedQuality() {
    const checked = form.querySelector('input[name="quality"]:checked');
    return checked ? checked.value : "192";
  }

  function setButtonLoading(btn, loading, labelWhileLoading, defaultLabel) {
    if (!btn) return;
    const label = btn.querySelector(".btn-label");
    const spinner = btn.querySelector(".btn-spinner");
    btn.disabled = loading;
    if (spinner) spinner.classList.toggle("hidden", !loading);
    if (label) {
      if (loading && labelWhileLoading) label.textContent = labelWhileLoading;
      if (!loading && defaultLabel) label.textContent = defaultLabel;
    }
  }

  function setBusy(state) {
    busy = state;
    fetchBtn.disabled = state;
    directConvertBtn.disabled = state;
    downloadMp3Btn.disabled = state;
    urlInput.disabled = state;
  }

  function hideFeedback() {
    errorBox.classList.add("hidden");
    successBox.classList.add("hidden");
  }

  function showError(message) {
    statusArea.classList.add("hidden");
    successBox.classList.add("hidden");
    errorText.textContent = message;
    errorBox.classList.remove("hidden");
  }

  function showSuccess(message) {
    statusArea.classList.add("hidden");
    errorBox.classList.add("hidden");
    successText.textContent = message;
    successBox.classList.remove("hidden");
  }

  function showStatus(message) {
    hideFeedback();
    statusText.textContent = message;
    statusArea.classList.remove("hidden");
  }

  function hideStatus() {
    statusArea.classList.add("hidden");
  }

  function updateClearVisibility() {
    clearBtn.classList.toggle("hidden", !urlInput.value.trim());
  }

  function parseFilenameFromHeader(disposition, fallbackTitle) {
    if (disposition) {
      const utf8Match = disposition.match(/filename\*\s*=\s*UTF-8''([^;]+)/i);
      if (utf8Match && utf8Match[1]) {
        try {
          return decodeURIComponent(utf8Match[1]);
        } catch (_) {}
      }
      const asciiMatch = disposition.match(/filename\s*=\s*"([^"]+)"|filename\s*=\s*([^;]+)/i);
      const raw = (asciiMatch && (asciiMatch[1] || asciiMatch[2])) || "";
      if (raw.trim()) return raw.trim();
    }
    const base = (fallbackTitle || "tiktok-audio")
      .replace(/[\\/:*?"<>|]+/g, " ")
      .replace(/\s+/g, " ")
      .trim()
      .slice(0, 70);
    return `${base || "tiktok-audio"}.mp3`;
  }

  function loadHistory() {
    try {
      const parsed = JSON.parse(localStorage.getItem(HISTORY_KEY) || "[]");
      return Array.isArray(parsed) ? parsed : [];
    } catch (_) {
      return [];
    }
  }

  function saveHistory(items) {
    try {
      localStorage.setItem(HISTORY_KEY, JSON.stringify(items.slice(0, MAX_HISTORY)));
    } catch (_) {}
  }

  function addToHistory(entry) {
    const items = loadHistory().filter((item) => item.url !== entry.url);
    items.unshift({
      url: entry.url,
      title: entry.title || "مقطع صوتي من TikTok",
      quality: entry.quality || "192",
      at: new Date().toISOString(),
    });
    saveHistory(items);
    renderHistory();
  }

  function renderHistory() {
    const items = loadHistory();
    historyList.innerHTML = "";
    if (!items.length) {
      historySection.classList.add("hidden");
      return;
    }
    historySection.classList.remove("hidden");

    for (const item of items) {
      const li = document.createElement("li");
      li.className = "history-item";

      const info = document.createElement("div");
      info.className = "history-info";

      const title = document.createElement("div");
      title.className = "history-title";
      title.textContent = item.title;

      const meta = document.createElement("div");
      meta.className = "history-meta";
      meta.textContent = `جودة ${item.quality} kbps`;

      info.append(title, meta);

      const reuseBtn = document.createElement("button");
      reuseBtn.type = "button";
      reuseBtn.className = "history-reuse-btn";
      reuseBtn.textContent = "استخدام";
      reuseBtn.addEventListener("click", () => {
        urlInput.value = item.url;
        updateClearVisibility();
        urlInput.focus();
        window.scrollTo({ top: 0, behavior: "smooth" });
        fetchInfo(item.url);
      });

      li.append(info, reuseBtn);
      historyList.append(li);
    }
  }

  async function fetchInfo(rawUrl) {
    const url = rawUrl.trim();
    if (!url) {
      showError("يرجى لصق رابط فيديو TikTok أولاً.");
      urlInput.focus();
      return;
    }
    if (busy) return;

    previewBox.classList.add("hidden");
    currentVideo = null;
    setBusy(true);
    setButtonLoading(fetchBtn, true, "جارٍ الجلب...", "جلب المقطع");
    showStatus("جارٍ قراءة بيانات الفيديو من TikTok...");

    try {
      const res = await fetch("/api/info", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
        },
        body: JSON.stringify({ url }),
      });

      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        showError(data.error || "تعذر قراءة بيانات الفيديو، تحقق من الرابط وحاول مجدداً.");
        return;
      }

      currentVideo = data;
      previewTitle.textContent = data.title || "مقطع صوتي من TikTok";
      previewMeta.textContent = `${data.uploader || "مستخدم TikTok"} • جاهز للتحويل بجودة ${getSelectedQuality()} kbps`;
      previewDuration.textContent = data.duration_formatted || "غير محدد";

      if (data.thumbnail) {
        previewThumb.src = data.thumbnail;
        previewThumb.parentElement.classList.remove("hidden");
      } else {
        previewThumb.removeAttribute("src");
        previewThumb.parentElement.classList.add("hidden");
      }

      hideStatus();
      hideFeedback();
      previewBox.classList.remove("hidden");
    } catch (_) {
      showError("تعذر الاتصال بالخادم، تحقق من اتصال الإنترنت وحاول مرة أخرى.");
    } finally {
      setBusy(false);
      setButtonLoading(fetchBtn, false, "", "جلب المقطع");
    }
  }

  async function convertAndDownload(rawUrl, titleHint) {
    const url = rawUrl.trim();
    if (!url) {
      showError("يرجى لصق رابط فيديو TikTok أولاً.");
      urlInput.focus();
      return;
    }
    if (busy) return;

    const quality = getSelectedQuality();
    setBusy(true);
    setButtonLoading(downloadMp3Btn, true, "جارٍ التحويل...", "تحميل MP3");
    showStatus("جارٍ استخراج الصوت وتحويله إلى MP3... قد يستغرق ذلك بضع ثوانٍ.");

    try {
      const res = await fetch("/convert", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json, audio/mpeg",
        },
        body: JSON.stringify({ url, quality }),
      });

      const contentType = res.headers.get("Content-Type") || "";
      if (!res.ok || contentType.includes("application/json")) {
        const data = await res.json().catch(() => ({}));
        showError(data.error || "تعذر تحويل الفيديو إلى MP3. يرجى المحاولة مجدداً.");
        return;
      }

      const blob = await res.blob();
      const filename = parseFilenameFromHeader(
        res.headers.get("Content-Disposition"),
        titleHint || (currentVideo && currentVideo.title)
      );

      const objectUrl = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = objectUrl;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(objectUrl), 15000);

      addToHistory({
        url,
        title: titleHint || (currentVideo && currentVideo.title) || filename.replace(/\.mp3$/i, ""),
        quality,
      });

      showSuccess(`تم تحويل المقطع بنجاح وحُفظ باسم: ${filename}`);
    } catch (_) {
      showError("حدث خطأ أثناء الاتصال بالخادم أثناء التحويل. يرجى المحاولة مجدداً.");
    } finally {
      setBusy(false);
      setButtonLoading(downloadMp3Btn, false, "", "تحميل MP3");
    }
  }

  // Events
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    fetchInfo(urlInput.value);
  });

  directConvertBtn.addEventListener("click", () => {
    convertAndDownload(urlInput.value, null);
  });

  downloadMp3Btn.addEventListener("click", () => {
    const targetUrl = (currentVideo && currentVideo.webpage_url) || urlInput.value;
    convertAndDownload(targetUrl, currentVideo && currentVideo.title);
  });

  resetBtn.addEventListener("click", () => {
    currentVideo = null;
    previewBox.classList.add("hidden");
    hideFeedback();
    hideStatus();
    urlInput.value = "";
    updateClearVisibility();
    urlInput.focus();
  });

  urlInput.addEventListener("input", () => {
    updateClearVisibility();
    if (!errorBox.classList.contains("hidden")) hideFeedback();
  });

  clearBtn.addEventListener("click", () => {
    urlInput.value = "";
    updateClearVisibility();
    hideFeedback();
    urlInput.focus();
  });

  pasteBtn.addEventListener("click", async () => {
    try {
      const text = await navigator.clipboard.readText();
      if (text && text.trim()) {
        urlInput.value = text.trim();
        updateClearVisibility();
        hideFeedback();
      } else {
        showError("الحافظة فارغة حالياً.");
      }
    } catch (_) {
      urlInput.focus();
      showError("لم نتمكن من قراءة الحافظة تلقائياً. استخدم Ctrl+V أو اللصق اليدوي.");
    }
  });

  form.querySelectorAll('input[name="quality"]').forEach((radio) => {
    radio.addEventListener("change", () => {
      if (currentVideo) {
        previewMeta.textContent = `${currentVideo.uploader || "مستخدم TikTok"} • جاهز للتحويل بجودة ${getSelectedQuality()} kbps`;
      }
    });
  });

  clearHistoryBtn.addEventListener("click", () => {
    try {
      localStorage.removeItem(HISTORY_KEY);
    } catch (_) {}
    renderHistory();
  });

  themeToggle.addEventListener("click", () => {
    const current = document.documentElement.getAttribute("data-theme") || "light";
    const next = current === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    try {
      localStorage.setItem("theme", next);
    } catch (_) {}
  });

  updateClearVisibility();
  renderHistory();
})();
