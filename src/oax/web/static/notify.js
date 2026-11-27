// 상단 알림(ADR-110): 30초마다(화면을 다시 볼 때도) /notifications를 읽어 종의 숫자 · 목록을 채운다.
// 새 "초안 완료 · 실패"가 오면 화면 위에 안내를 띄우고, 브라우저 알림을 켰으면 시스템 알림도 보낸다.
// 누르면 그 공고의 제안서(#proposal)로 간다. 공고 제목은 사이트 글이라 글자로만 넣는다(innerHTML 금지).
(() => {
  const bells = Array.from(document.querySelectorAll("[data-bell]"));
  const panel = document.querySelector("[data-bell-panel]");
  const toastArea = document.querySelector("[data-toast-area]");
  if (!bells.length || !panel) return;

  const POLL_MS = 30000;
  const ANNOUNCED_KEY = "oax-announced-id"; // 이 브라우저가 이미 띄운 알림의 마지막 id
  let data = null;

  const el = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  };

  const timeText = (iso) => {
    const at = new Date(iso);
    const pad = (n) => String(n).padStart(2, "0");
    return `${pad(at.getMonth() + 1)}-${pad(at.getDate())} ${pad(at.getHours())}:${pad(at.getMinutes())}`;
  };

  const markRead = (upTo) => {
    if (!upTo) return Promise.resolve();
    return fetch("/notifications/read", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ up_to: upTo }),
      keepalive: true,
    }).catch(() => {});
  };

  const renderCount = () => {
    const unread = data ? data.unread : 0;
    for (const bell of bells) {
      const count = bell.querySelector("[data-bell-count]");
      count.hidden = unread === 0;
      count.textContent = unread > 9 ? "9+" : String(unread);
      bell.setAttribute("aria-label", unread ? `알림 ${unread}개 안 읽음` : "알림");
    }
  };

  const renderPanel = () => {
    panel.replaceChildren();
    if (!data) {
      panel.append(el("p", "muted", "알림을 읽지 못했다. 잠시 뒤 다시 본다."));
      return;
    }
    if (data.drafting.length) {
      panel.append(el("h3", "bell-head", `초안 만드는 중 ${data.drafting.length}건`));
      const list = el("ul", "bell-list");
      for (const draft of data.drafting) {
        const link = el("a", "bell-item");
        link.href = draft.url;
        link.append(el("span", "bell-title", draft.title), el("span", "bell-meta", draft.status));
        const item = el("li");
        item.append(link);
        list.append(item);
      }
      panel.append(list);
    }
    panel.append(el("h3", "bell-head", "알림"));
    if (!data.items.length) {
      panel.append(el("p", "muted", "초안 · 지원이 끝나면 여기에 알린다."));
    } else {
      const list = el("ul", "bell-list");
      for (const entry of data.items) {
        const link = el("a", `bell-item${entry.unread ? " unread" : ""}${entry.kind.endsWith("_failed") ? " failed" : ""}`);
        link.href = entry.url;
        link.append(
          el("span", "bell-title", entry.title),
          el("span", "bell-meta", `${entry.label} · ${timeText(entry.at)}`),
        );
        const item = el("li");
        item.append(link);
        list.append(item);
      }
      panel.append(list);
    }
    if ("Notification" in window && Notification.permission === "default") {
      const enable = el("button", "button bell-permission", "브라우저 알림 켜기");
      enable.type = "button";
      enable.addEventListener("click", () => {
        Notification.requestPermission().then(renderPanel);
      });
      panel.append(enable);
    }
  };

  const showToast = (entry, more) => {
    if (!toastArea) return;
    const toast = el("div", `toast${entry.kind.endsWith("_failed") ? " failed" : ""}`);
    const link = el("a", "toast-link");
    link.href = entry.url;
    link.append(el("strong", "", entry.label), el("span", "toast-title", entry.title));
    if (more > 0) link.append(el("span", "toast-more", `외 ${more}건`));
    link.addEventListener("click", () => { markRead(entry.id); });
    const close = el("button", "toast-close", "×");
    close.type = "button";
    close.setAttribute("aria-label", "닫기");
    close.addEventListener("click", () => toast.remove());
    toast.append(link, close);
    toastArea.replaceChildren(toast);
    setTimeout(() => toast.remove(), 15000);
  };

  const systemNotify = (entry) => {
    if (!("Notification" in window) || Notification.permission !== "granted") return;
    try {
      const note = new Notification(`oax · ${entry.label}`, { body: entry.title, tag: `oax-${entry.id}` });
      note.onclick = () => {
        window.focus();
        markRead(entry.id).then(() => { location.href = entry.url; });
      };
    } catch (error) {
      // 일부 휴대폰 브라우저는 페이지에서 바로 만드는 알림을 막는다. 화면 안내만 쓴다.
    }
  };

  const announce = () => {
    const saved = localStorage.getItem(ANNOUNCED_KEY);
    const stored = Number(saved || 0);
    if (saved === null) {
      // 이 브라우저에서 처음: 예전 알림을 한꺼번에 띄우지 않는다.
      localStorage.setItem(ANNOUNCED_KEY, String(data.latest_id));
      return;
    }
    const fresh = data.items.filter((entry) => entry.unread && entry.id > stored);
    if (fresh.length) {
      showToast(fresh[0], fresh.length - 1);
      fresh.slice(0, 3).forEach(systemNotify);
    }
    if (data.latest_id > stored) localStorage.setItem(ANNOUNCED_KEY, String(data.latest_id));
  };

  const refresh = async () => {
    try {
      const response = await fetch("/notifications", { headers: { Accept: "application/json" }, cache: "no-store" });
      if (!response.ok) return;
      data = await response.json();
    } catch (error) {
      return;
    }
    renderCount();
    if (!panel.hidden) renderPanel();
    announce();
  };

  const closePanel = () => {
    panel.hidden = true;
    bells.forEach((bell) => bell.setAttribute("aria-expanded", "false"));
  };

  const openPanel = (bell) => {
    if (toastArea) toastArea.replaceChildren(); // 목록을 가리지 않게 안내를 닫는다
    renderPanel();
    panel.hidden = false;
    bell.setAttribute("aria-expanded", "true");
    if (data && data.unread) {
      markRead(data.latest_id);
      data.unread = 0;
      renderCount();
    }
  };

  for (const bell of bells) {
    bell.addEventListener("click", (event) => {
      event.stopPropagation();
      if (panel.hidden) openPanel(bell);
      else closePanel();
    });
  }
  document.addEventListener("click", (event) => {
    if (!panel.hidden && !panel.contains(event.target)) closePanel();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !panel.hidden) closePanel();
  });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refresh();
  });

  refresh();
  // 다른 탭을 보고 있어도 읽는다(그래야 시스템 알림이 간다). 브라우저가 뒤 탭은 알아서 늦춘다.
  setInterval(refresh, POLL_MS);
})();
