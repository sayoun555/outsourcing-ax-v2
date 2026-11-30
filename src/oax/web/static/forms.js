// 저장하지 않은 제안서 수정이 있으면 "지원"을 막는다(ADR-070). 서버도 사람이 본 제안서 version을
// 확인하지만, 화면에만 있는 수정은 서버가 알 수 없다.
(() => {
  const proposal = document.querySelector("[data-proposal-form]");
  const decision = document.querySelector("[data-decision-form]");
  if (!proposal || !decision) return;
  let dirty = false;
  proposal.addEventListener("input", () => { dirty = true; });
  proposal.addEventListener("submit", () => { dirty = false; });
  decision.addEventListener("submit", (event) => {
    if (dirty && event.submitter && event.submitter.value === "APPLY") {
      event.preventDefault();
      window.alert("저장하지 않은 제안서 수정이 있다. 아래 제안서의 \"저장\"을 먼저 누른다.");
    }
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
