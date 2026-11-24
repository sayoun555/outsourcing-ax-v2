// 차트 툴팁 · 십자선. 값은 textContent로만 넣는다(공고에서 온 글은 신뢰할 수 없다).
(() => {
  const tip = document.createElement("div");
  tip.className = "viz-tooltip";
  tip.hidden = true;
  tip.setAttribute("role", "status");
  document.body.append(tip);

  function render(rows) {
    tip.replaceChildren();
    for (const row of rows) {
      const line = document.createElement("div");
      line.className = "viz-tooltip-row";
      if (row.key) {
        const key = document.createElement("span");
        key.className = "viz-key";
        key.style.background = `var(${row.key})`;
        line.append(key);
      }
      const value = document.createElement("strong");
      value.textContent = row.value;
      line.append(value);
      if (row.label) {
        const label = document.createElement("span");
        label.textContent = row.label;
        line.append(label);
      }
      tip.append(line);
    }
  }

  function place(x, y) {
    const pad = 12;
    const box = tip.getBoundingClientRect();
    const left = Math.min(x + pad, window.innerWidth - box.width - pad);
    const top = Math.max(pad, y - box.height - pad);
    tip.style.left = `${left}px`;
    tip.style.top = `${top}px`;
  }

  function crosshair(mark, visible) {
    const x = mark.dataset.crosshairX;
    const line = mark.closest("svg")?.querySelector(".crosshair");
    if (!x || !line) return;
    line.setAttribute("x1", x);
    line.setAttribute("x2", x);
    line.setAttribute("visibility", visible ? "visible" : "hidden");
  }

  for (const mark of document.querySelectorAll("[data-tip]")) {
    let rows;
    try {
      rows = JSON.parse(mark.dataset.tip);
    } catch {
      continue;
    }
    const show = (x, y) => {
      render(rows);
      tip.hidden = false;
      place(x, y);
      crosshair(mark, true);
    };
    const hide = () => {
      tip.hidden = true;
      crosshair(mark, false);
    };
    mark.addEventListener("pointermove", (event) => show(event.clientX, event.clientY));
    mark.addEventListener("pointerleave", hide);
    mark.addEventListener("focus", () => {
      const box = mark.getBoundingClientRect();
      show(box.left + box.width / 2, box.top);
    });
    mark.addEventListener("blur", hide);
  }
})();
