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
