// 使用者管理：API 金鑰顯示/隱藏、複製，以及詳情展開。
(function () {
  "use strict";

  function flash(btn, text) {
    const original = btn.getAttribute("data-label") || btn.getAttribute("aria-label") || "";
    if (!btn.hasAttribute("data-label")) btn.setAttribute("data-label", original);
    btn.classList.add("is-done");
    btn.setAttribute("aria-label", text);
    window.clearTimeout(btn._resetTimer);
    btn._resetTimer = window.setTimeout(function () {
      btn.classList.remove("is-done");
      btn.setAttribute("aria-label", original);
    }, 1600);
  }

  async function copyText(value) {
    if (navigator.clipboard && window.isSecureContext) {
      try { await navigator.clipboard.writeText(value); return true; } catch (e) { /* fall through */ }
    }
    try {
      const ta = document.createElement("textarea");
      ta.value = value;
      ta.setAttribute("readonly", "");
      ta.style.position = "absolute";
      ta.style.left = "-9999px";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      document.body.removeChild(ta);
      return ok;
    } catch (e) {
      return false;
    }
  }

  document.addEventListener("click", function (event) {
    const copyBtn = event.target.closest(".js-copy-key");
    if (copyBtn) {
      copyText(copyBtn.getAttribute("data-key") || "").then(function (ok) {
        flash(copyBtn, ok ? "已複製" : "複製失敗");
      });
      return;
    }

    const revealBtn = event.target.closest(".js-reveal-key");
    if (revealBtn) {
      const field = revealBtn.closest(".user-key-field");
      const value = field && field.querySelector(".js-key-value");
      if (!value) return;
      const showing = revealBtn.getAttribute("aria-pressed") === "true";
      value.textContent = showing ? value.getAttribute("data-mask") : value.getAttribute("data-full");
      value.classList.toggle("is-revealed", !showing);
      revealBtn.setAttribute("aria-pressed", showing ? "false" : "true");
      return;
    }

    const toggleBtn = event.target.closest(".js-toggle-detail");
    if (toggleBtn) {
      const panel = document.getElementById(toggleBtn.getAttribute("aria-controls"));
      if (!panel) return;
      const open = panel.hasAttribute("hidden");
      if (open) panel.removeAttribute("hidden"); else panel.setAttribute("hidden", "");
      toggleBtn.setAttribute("aria-expanded", open ? "true" : "false");
      toggleBtn.textContent = open ? "收合詳情" : "查看詳情";
    }
  });
})();
