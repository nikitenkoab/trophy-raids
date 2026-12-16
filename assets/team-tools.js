// Интерактивные чек-листы (сохранение в браузере) и экспорт заметок/отчётов в чат MAX
(function () {
  function initChecklists() {
    const containers = document.querySelectorAll(".team-checklist");
    containers.forEach((box) => {
      const id = box.getAttribute("data-checklist-id") || window.location.pathname;
      const storageKey = "trophy_checklist_" + id;
      const saved = JSON.parse(localStorage.getItem(storageKey) || "{}");
      const checkboxes = Array.from(box.querySelectorAll('input[type="checkbox"]'));

      if (!checkboxes.length) return;

      checkboxes.forEach((cb, idx) => {
        cb.disabled = false;
        if (saved[idx]) cb.checked = true;
      });

      const toolbar = document.createElement("div");
      toolbar.className = "team-toolbar";

      const progress = document.createElement("span");
      progress.className = "team-progress";

      const copyBtn = document.createElement("button");
      copyBtn.type = "button";
      copyBtn.className = "team-btn team-btn-primary";
      copyBtn.textContent = "📋 Скопировать отчёт для MAX";

      const resetBtn = document.createElement("button");
      resetBtn.type = "button";
      resetBtn.className = "team-btn team-btn-secondary";
      resetBtn.textContent = "Сбросить";

      const status = document.createElement("span");
      status.className = "max-feedback-status";

      toolbar.append(progress, copyBtn, resetBtn, status);
      box.prepend(toolbar);

      function update() {
        const state = {};
        let done = 0;
        checkboxes.forEach((cb, idx) => {
          state[idx] = cb.checked;
          if (cb.checked) done++;
        });
        localStorage.setItem(storageKey, JSON.stringify(state));
        progress.textContent = `Готово: ${done} из ${checkboxes.length}`;
      }

      checkboxes.forEach((cb) => cb.addEventListener("change", update));
      update();

      resetBtn.addEventListener("click", () => {
        if (!confirm("Сбросить все галочки в этом чек-листе?")) return;
        checkboxes.forEach((cb) => (cb.checked = false));
        update();
      });

      copyBtn.addEventListener("click", async () => {
        const title = document.querySelector("h1")?.textContent?.trim() || "Чек-лист";
        const lines = [`📌 ${title}`, `Ссылка: ${window.location.href}`, ""];
        const doneItems = [];
        const todoItems = [];

        checkboxes.forEach((cb) => {
          const text = cb.parentElement ? cb.parentElement.textContent.trim() : "";
          if (cb.checked) doneItems.push(`✅ ${text}`);
          else todoItems.push(`⬜ ${text}`);
        });

        lines.push(`Выполнено: ${doneItems.length} из ${checkboxes.length}`);
        if (todoItems.length) {
          lines.push("", "Осталось сделать:");
          lines.push(...todoItems);
        } else {
          lines.push("", "🔥 Всё проверено, машина готова к старту!");
        }

        try {
          await navigator.clipboard.writeText(lines.join("\n"));
          status.textContent = "Скопировано! Вставьте в чат MAX";
          setTimeout(() => (status.textContent = ""), 3500);
        } catch {
          prompt("Скопируйте текст для MAX:", lines.join("\n"));
        }
      });
    });
  }

  function initMaxFeedback() {
    const article = document.querySelector("article.md-content__inner");
    if (!article || article.querySelector(".max-feedback-box")) return;

    const box = document.createElement("div");
    box.className = "max-feedback-box";
    box.innerHTML = `
      <h4>💬 Заметка, вопрос или правка по этой странице → в чат MAX</h4>
      <input type="text" class="max-author" placeholder="Ваше имя (например: Механик / Штурман)" />
      <textarea rows="3" class="max-note" placeholder="Напишите вопрос, замечание или что уже сделано..."></textarea>
      <button type="button" class="team-btn team-btn-primary max-copy-btn">📋 Скопировать для MAX</button>
      <span class="max-feedback-status"></span>
    `;
    article.appendChild(box);

    const authorInput = box.querySelector(".max-author");
    const noteInput = box.querySelector(".max-note");
    const btn = box.querySelector(".max-copy-btn");
    const status = box.querySelector(".max-feedback-status");

    authorInput.value = localStorage.getItem("trophy_member_name") || "";
    authorInput.addEventListener("input", () => {
      localStorage.setItem("trophy_member_name", authorInput.value);
    });

    btn.addEventListener("click", async () => {
      const note = noteInput.value.trim();
      if (!note) {
        status.textContent = "Сначала напишите текст заметки";
        return;
      }
      const author = authorInput.value.trim() || "Команда";
      const pageTitle = document.querySelector("h1")?.textContent?.trim() || document.title;
      const msg = `💬 [${pageTitle}] (${author}):\n${note}\n🔗 ${window.location.href}`;

      try {
        await navigator.clipboard.writeText(msg);
        status.textContent = "Скопировано! Вставьте в чат MAX";
        noteInput.value = "";
        setTimeout(() => (status.textContent = ""), 3500);
      } catch {
        prompt("Скопируйте текст для MAX:", msg);
      }
    });
  }

  function initAll() {
    initChecklists();
    initMaxFeedback();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initAll);
  } else {
    initAll();
  }
})();
