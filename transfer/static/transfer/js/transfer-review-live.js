(() => {
  const panel = document.getElementById("live-transfer-status");
  if (!panel) return;
  const endpoint = panel.dataset.statusUrl;
  const listPanel = document.querySelector(".transfer-review-list-panel");
  const connection = document.getElementById("transfer-live-connection");
  const bulkActions = document.getElementById("transfer-bulk-actions");
  const bulkSkipForm = document.getElementById("transfer-skip-all-form");
  const cancelForm = document.getElementById("transfer-cancel-form");
  cancelForm?.addEventListener("submit", event => {
    if (!window.confirm("Отменить перенос? Если запрос уже ушёл во внешний сервис, его результат может потребовать сверки.")) event.preventDefault();
  });
  bulkSkipForm?.addEventListener("submit", event => {
    if (!window.confirm("Пропустить все оставшиеся композиции? Это действие завершит ручную проверку.")) event.preventDefault();
  });
  const csrf = document.querySelector("#transfer-ajax-csrf [name=csrfmiddlewaretoken]")?.value || "";
  const names = {queued: "В очереди", running: "Выполняется", review: "Требует проверки", completed: "Завершён", failed: "Ошибка"};
  const stageNames = {queued: "Ожидает запуска", preparing: "Подготовка подключения", matching: "Поиск совпадений", publishing: "Создание плейлиста и добавление треков", review: "Ожидает ручной проверки", completed: "Завершено", failed: "Ошибка"};
  let stopped = false, inFlight = false, failures = 0, timer = null, pollCount = 0;
  let lastItemsSignature = "", lastItemsCursor = "";
  let liveItems = new Map();
  const text = (node, value) => { if (node) node.textContent = String(value ?? ""); };
  const el = (tag, cls, value) => { const node = document.createElement(tag); if (cls) node.className = cls; if (value !== undefined) node.textContent = String(value); return node; };
  const hidden = (form, name, value) => { const input = el("input"); input.type = "hidden"; input.name = name; input.value = value; form.append(input); };
  const postForm = (action, fields, cls, label) => {
    const form = el("form", cls); form.action = action; form.method = "post";
    hidden(form, "csrfmiddlewaretoken", csrf);
    Object.entries(fields).forEach(([key, value]) => hidden(form, key, value));
    const button = el("button", "secondary-button", label); button.type = "submit"; form.append(button); return form;
  };
  const renderItems = data => {
    const signature = JSON.stringify({
      status: data.status,
      first_pending_id: data.first_pending_id,
      items: data.items || [],
    });
    if (signature === lastItemsSignature && document.getElementById("transfer-items-list")) return;
    lastItemsSignature = signature;
    let list = document.getElementById("transfer-items-list");
    if (!list) {
      const placeholder = listPanel?.querySelector(".transfer-running-empty");
      list = el("div", "review-list"); list.id = "transfer-items-list"; list.setAttribute("aria-live", "polite");
      if (placeholder) placeholder.replaceWith(list); else listPanel?.append(list);
    }
    if (!["queued", "running"].includes(data.status)) {
      listPanel?.querySelector(".transfer-running-empty")?.remove();
    }
    list.replaceChildren();
    (data.items || []).forEach(item => {
      const isCurrent = item.id === data.first_pending_id;
      const article = el("article", "review-item transfer-review-item" + (isCurrent ? " is-current" : ""));
      const track = el("div", "review-track");
      track.append(el("span", "track-position", String(item.position).padStart(2, "0")));
      const copy = el("div"); copy.append(el("strong", "", item.title)); copy.append(el("small", "", item.artist + (item.album ? " · " + item.album : ""))); track.append(copy);
      const state = item.status === "matched" ? ["review-state state-matched", "✓ Добавлен"] : item.status === "skipped" ? ["review-state state-skipped", "Пропущен"] : item.status === "found" ? ["review-state state-found", "Совпадение найдено"] : item.status === "matching" ? ["review-state state-matching", data.status === "failed" ? "Не обработан" : "Ищем совпадение…"] : ["review-state state-pending", "Нужно сопоставить"];
      track.append(el("span", state[0], state[1])); article.append(track);
      if (item.status === "pending" && isCurrent && ["review", "completed"].includes(data.status)) {
        const actions = el("div", "transfer-item-action");
        actions.append(el("p", "", "Автоматически точное совпадение не найдено. Найдите нужную версию вручную или пропустите композицию."));
        const search = el("form", "review-search-form"); search.action = panel.dataset.searchUrl.replace("00000000-0000-0000-0000-000000000000", item.id); search.method = "post";
        hidden(search, "csrfmiddlewaretoken", csrf);
        const input = el("input"); input.name = "query"; input.maxLength = 180; input.value = item.artist + " " + item.title; input.setAttribute("aria-label", "Поисковый запрос"); search.append(input);
        const searchButton = el("button", "secondary-button", "Найти варианты"); searchButton.type = "submit"; search.append(searchButton); actions.append(search);
        if (item.candidates?.length) {
          const candidates = el("div", "candidate-list"); candidates.append(el("span", "section-kicker", "НАЙДЕННЫЕ ВАРИАНТЫ"));
          item.candidates.forEach(candidate => {
            const row = el("div", "candidate-row"), candidateCopy = el("div");
            candidateCopy.append(el("strong", "", candidate.title)); candidateCopy.append(el("small", "", candidate.artist)); row.append(candidateCopy);
            row.append(postForm(panel.dataset.selectUrl.replace("00000000-0000-0000-0000-000000000000", item.id), {candidate_id: candidate.id}, "", "Перенести этот вариант"));
            if (candidate.has_url) {
              const open = el("a", "candidate-open");
              open.href = panel.dataset.candidateUrl
                .replace("00000000-0000-0000-0000-000000000000", item.id)
                .replace("CANDIDATE_ID", encodeURIComponent(candidate.id));
              open.target = "_blank"; open.rel = "noopener noreferrer"; open.setAttribute("aria-label", "Открыть вариант");
              row.append(open);
            }
            candidates.append(row);
          });
          actions.append(candidates);
        }
        actions.append(postForm(panel.dataset.skipUrl.replace("00000000-0000-0000-0000-000000000000", item.id), {}, "skip-form", "Пропустить эту композицию"));
        article.append(actions);
      } else if (item.status === "matching") article.append(el("p", "transfer-item-waiting", data.status === "failed" ? "Поиск остановился до обработки этой композиции." : "Ищем подходящую композицию в целевом сервисе."));
      else if (item.status === "found") article.append(el("p", "transfer-item-waiting", data.status === "failed" ? "Совпадение найдено, но подтверждение добавления не получено из-за ошибки." : "Совпадение найдено. Ожидаем подтверждения добавления в плейлист."));
      else if (item.status === "pending" && data.status === "running") article.append(el("p", "transfer-item-waiting", "Автоматическое совпадение не найдено. Ручная проверка откроется после завершения поиска."));
      else if (item.status === "pending") article.append(el("p", "transfer-item-waiting", "В очереди на ручную проверку. Этот трек станет доступен после решения по предыдущим композициям."));
      else article.append(el("p", "transfer-item-result", item.status === "matched" ? "Композиция успешно добавлена в целевой плейлист." : "Композиция не добавлена в целевой плейлист."));
      list.append(article);
    });
    if (!data.items?.length) list.append(el("div", "empty-state", "Для этого переноса пока нет данных о композициях."));
    if (data.status === "completed" && !listPanel.querySelector(".review-complete")) {
      const done = el("div", "review-complete"); done.append(el("span", "", "✓"), el("strong", "", "Перенос обработан полностью"), el("p", "", "Все композиции получили итоговый статус."));
      const link = el("a", "secondary-button", "Вернуться в библиотеку"); link.href = "{% url 'library' %}"; done.append(link); listPanel.append(done);
    }
  };
  const update = data => {
    const value = Math.max(0, Math.min(100, Number(data.progress) || 0));
    text(document.getElementById("transfer-progress-percent"), value + "%");
    text(document.getElementById("transfer-stage-heading"), data.status === "queued" ? "Перенос ожидает свободного обработчика" : data.status === "running" ? value + "% — " + (stageNames[data.stage] || "Выполнение задачи") : data.status === "failed" ? "Не удалось завершить перенос" : data.pending ? "Нужно разобрать оставшиеся треки" : "Все композиции обработаны");
    const bar = document.querySelector("#transfer-progress-track span"); if (bar) bar.style.width = value + "%";
    const progress = document.getElementById("transfer-progress-track"); if (progress) progress.setAttribute("aria-valuenow", String(value));
    text(document.getElementById("transfer-matched-count"), data.matched); text(document.getElementById("transfer-pending-count"), data.pending);
    text(document.getElementById("transfer-skipped-count"), data.skipped); text(document.getElementById("transfer-processed-count"), data.processed + " / " + data.total);
    text(document.getElementById("transfer-status-label"), names[data.status] || data.status); text(document.getElementById("transfer-stage-detail"), data.stage_detail || stageNames[data.stage] || data.stage);
    const indicator = document.getElementById("transfer-stage-indicator"); if (indicator) indicator.className = "transfer-stage-indicator status-" + data.status;
    if (data.target_url && !document.querySelector(".transfer-target-link")) {
      const header = document.querySelector(".transfer-review-heading");
      const link = el("a", "primary-button transfer-target-link", "Открыть плейлист");
      link.href = panel.dataset.targetOpenUrl; link.target = "_blank"; link.rel = "noopener noreferrer";
      header?.append(link);
    }
    if (bulkActions) {
      bulkActions.hidden = data.status !== "review" || !data.pending;
      text(document.getElementById("transfer-bulk-pending-count"), data.pending || 0);
    }
    const stageCopy = document.getElementById("transfer-stage-copy");
    if (stageCopy) { text(stageCopy.querySelector("strong"), data.status === "failed" ? "Перенос остановлен с ошибкой" : stageNames[data.stage] || names[data.status]); text(stageCopy.querySelector("span"), data.error || data.stage_detail || "Статус обновляется автоматически."); }
    if (data.status === "failed") {
      listPanel.querySelector(".transfer-running-empty")?.remove();
      document.getElementById("transfer-items-list")?.remove();
      let failed = listPanel.querySelector(".transfer-failed-panel");
      if (!failed) { failed = el("div", "transfer-failed-panel"); listPanel.prepend(failed); }
      failed.replaceChildren(el("strong", "", "Что произошло?"), el("p", "", data.error || "Не удалось завершить перенос."));
    }
    if (["running", "review", "completed", "failed"].includes(data.status)) renderItems(data);
    if (!["queued", "running"].includes(data.status)) listPanel?.querySelector(".transfer-running-empty")?.remove();
    text(document.getElementById("transfer-page-title"), data.status === "failed" ? "Перенос не выполнен" : data.status === "completed" ? "Перенос завершён" : data.status === "review" ? "Проверка переноса" : "Перенос выполняется");
    panel.dataset.transferStatus = data.status;
    if (!data.is_active) document.getElementById("transfer-cancel-form")?.remove();
  };
  const refresh = async () => {
    const url = new URL(endpoint, window.location.href);
    const forceFullSnapshot = ++pollCount % 10 === 0;
    if (!forceFullSnapshot && lastItemsCursor && ["running", "review"].includes(panel.dataset.transferStatus)) {
      url.searchParams.set("items_since", lastItemsCursor);
    }
    const response = await fetch(url.toString(), {headers: {"Accept": "application/json"}, credentials: "same-origin", cache: "no-store"});
    if (!response.ok) throw new Error("status request failed");
    const data = await response.json();
    if (!forceFullSnapshot && ["running", "review"].includes(data.status) && lastItemsCursor) {
      (data.items || []).forEach(item => liveItems.set(item.id, item));
      data.items = [...liveItems.values()].sort((a, b) => a.position - b.position);
    } else {
      liveItems = new Map((data.items || []).map(item => [item.id, item]));
    }
    lastItemsCursor = data.items_cursor || "";
    update(data); return data;
  };
  const poll = async () => {
    if (stopped || inFlight || document.hidden) return;
    inFlight = true;
    try {
      const data = await refresh(); failures = 0; text(connection, "● Обновления подключены · синхронизация активна");
      if (!data.is_active && ["completed", "failed"].includes(data.status)) stopped = true;
    } catch (error) { failures += 1; text(connection, "Нет связи с сервером · повторное подключение…"); }
    finally { inFlight = false; if (!stopped) timer = window.setTimeout(poll, Math.min(8000, (panel.dataset.transferStatus === "review" ? 5000 : 1400) + failures * 1200)); }
  };
  listPanel?.addEventListener("submit", async event => {
    const form = event.target.closest("form");
    if (!form || !/(\/search\/|\/select\/|\/skip\/)$/.test(new URL(form.action).pathname)) return;
    event.preventDefault();
    const button = form.querySelector("button[type=submit]");
    if (button?.disabled) return;
    if (button) { button.disabled = true; button.dataset.originalText = button.textContent; button.textContent = "Выполняем…"; }
    text(connection, "Сохраняем действие…");
    try {
      const response = await fetch(form.action, {method: "POST", body: new FormData(form), headers: {"Accept": "application/json", "X-Requested-With": "XMLHttpRequest"}, credentials: "same-origin"});
      const result = await response.json(); if (!response.ok) throw new Error(result.error || "Не удалось выполнить действие.");
      await refresh(); text(connection, result.message || "Изменения сохранены.");
    } catch (error) { text(connection, error.message || "Ошибка соединения. Попробуйте ещё раз."); if (button) { button.disabled = false; button.textContent = button.dataset.originalText || "Повторить"; } }
  });
  document.addEventListener("visibilitychange", () => { if (!document.hidden && !stopped) { clearTimeout(timer); poll(); } });
  poll();
})();
