// 제안서 자동 저장(ADR-163). 사용자: "초안 되면 자동저장 해야지 또 저장을 요구하네 그리고 오토세이브도
// 있어야하고". 고치고 1.5초 쉬거나 칸을 벗어나면 저장한다. 저장하면 결재 폼의 "본 제안서" version도
// 바꿔(ADR-070), 지원할 때 다시 저장하라고 하지 않는다. 지원 · 초안 단추를 누를 때 저장할 것이 남아
// 있으면 먼저 저장하고 보낸다. 스크립트가 없으면 "지금 저장" 단추로 예전처럼 저장한다.
(() => {
  const proposal = document.querySelector("[data-proposal-form]");
  if (!proposal) return;
  const decision = document.querySelector("[data-decision-form]");
  const status = proposal.querySelector("[data-autosave-status]");
  const DELAY_MS = 1500;
  const content = () => {
    const data = new FormData(proposal);
    data.delete("proposal_version");
    return new URLSearchParams(data).toString();
  };
  let saved = content(); // 서버에 저장된 글
  let sent = saved; // 마지막으로 보낸 글(저장 중일 수 있다)
  let timer = null;
  let saving = null;
  let failure = null;
  const show = (text) => {
    if (status) status.textContent = text;
  };
  const setVersion = (version) => {
    document.querySelectorAll('input[name="proposal_version"]').forEach((input) => {
      input.value = String(version);
    });
  };
  async function post(text) {
    sent = text;
    show("저장 중…");
    try {
      const response = await fetch(proposal.action, {
        method: "POST",
        body: new FormData(proposal),
        headers: { "X-Requested-With": "fetch" },
        credentials: "same-origin",
        keepalive: true, // 저장 중에 화면을 떠나도 끝까지 보낸다
      });
      const result = await response
        .json()
        .catch(() => ({ ok: false, message: `저장하지 못했다(${response.status})` }));
      if (!response.ok || !result.ok) {
        failure = result.message || "저장하지 못했다";
        sent = saved;
        show(`자동 저장 실패: ${failure}`);
        return false;
      }
      setVersion(result.proposal_version);
      saved = text;
      failure = null;
      const time = new Date().toLocaleTimeString("ko-KR", { hour: "2-digit", minute: "2-digit" });
      show(content() === saved ? `자동 저장됨 ${time}` : "고치는 중…");
      return true;
    } catch (error) {
      failure = "연결이 끊겼다";
      sent = saved;
      show("자동 저장 실패: 연결이 끊겼다");
      return false;
    }
  }
  async function save() {
    clearTimeout(timer);
    timer = null;
    while (saving) await saving;
    const text = content();
    if (text === saved) return true;
    saving = post(text);
    const ok = await saving;
    saving = null;
    return ok;
  }
  proposal.addEventListener("input", () => {
    clearTimeout(timer);
    show("고치는 중…");
    timer = setTimeout(save, DELAY_MS);
  });
  proposal.addEventListener("focusout", () => {
    if (content() !== saved) save();
  });
  proposal.addEventListener("submit", (event) => {
    event.preventDefault(); // "지금 저장"도 같은 길로(화면을 옮기지 않는다)
    save();
  });
  window.addEventListener("beforeunload", (event) => {
    // 아직 보내지도 않은 수정이 있을 때만 묻는다(보낸 것은 keepalive로 끝까지 간다).
    if (content() !== sent) {
      event.preventDefault();
      event.returnValue = "";
    }
  });
  if (!decision) return;
  decision.addEventListener("submit", async (event) => {
    if (content() === saved && !saving) return; // 저장할 것이 없으면 그대로 보낸다
    event.preventDefault();
    const submitter = event.submitter;
    if (!(await save())) {
      window.alert(`제안서를 저장하지 못해 보내지 않았다: ${failure}`);
      return;
    }
    if (decision.requestSubmit) decision.requestSubmit(submitter || undefined);
    else decision.submit();
  });
})();

// 뒤로 가기(ADR-082): 이 사이트 안에서 왔으면 브라우저 기록으로 돌아가고(거르기 · 쪽이 그대로),
// 앱 화면처럼 기록이 없거나 다른 곳에서 왔으면 위 화면(href)으로 간다.
document.addEventListener("click", (event) => {
  const link = event.target.closest("a[data-back]");
  if (!link) return;
  let sameSite = false;
  try {
    sameSite = document.referrer !== "" && new URL(document.referrer).origin === location.origin;
  } catch (error) {
    sameSite = false;
  }
  if (sameSite && history.length > 1) {
    event.preventDefault();
    history.back();
  }
});

// 결재함 거르기 · 정렬(ADR-099): 선택칸을 바꾸면 곧바로 적용한다. "거르기" 단추를 따로 누르지
// 않아도 된다. 검색어 칸은 엔터나 단추로 적용한다(글자마다 새로 불러오지 않게).
document.addEventListener("change", (event) => {
  const select = event.target.closest("form[data-auto-submit] select");
  if (!select) return;
  if (select.form.requestSubmit) select.form.requestSubmit();
  else select.form.submit();
});

// 결재함 카드 목록: 아래 "더 보기"가 보이면 다음 쪽을 불러와 이어 붙인다(v1처럼, ADR-130).
// 자바스크립트가 없으면 "더 보기"는 그냥 다음 쪽 링크다.
(() => {
  const list = document.querySelector("[data-job-cards]");
  let more = document.querySelector("[data-more]");
  if (!list || !more || !("IntersectionObserver" in window)) return;
  let loading = false;
  const observer = new IntersectionObserver(async (entries) => {
    if (!entries.some((entry) => entry.isIntersecting) || loading || !more) return;
    loading = true;
    try {
      const response = await fetch(more.href, { headers: { "X-Requested-With": "fetch" } });
      if (!response.ok) throw new Error(String(response.status));
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      page.querySelectorAll("[data-job-card]").forEach((card) => list.appendChild(document.importNode(card, true)));
      const next = page.querySelector("[data-more]");
      const end = page.querySelector(".list-end");
      if (next) { more.href = next.href; more.textContent = next.textContent; }
      else { observer.disconnect(); more.replaceWith(end ? document.importNode(end, true) : document.createElement("span")); more = null; }
    } catch (error) {
      observer.disconnect(); // 실패하면 링크를 눌러 다음 쪽으로 간다
    } finally {
      loading = false;
    }
  }, { rootMargin: "200px" });
  observer.observe(more);
})();

// 넓은 화면에서는 접는 칸(data-open-wide)을 펼쳐 둔다. 휴대폰은 접힌 채로 둔다(결재함 필터, ADR-130).
document.querySelectorAll("[data-open-wide]").forEach((element) => {
  if (window.matchMedia("(min-width: 901px)").matches) element.open = true;
});
