// 화면 테마(ADR-090): 라이트(처음 값) · 다크 · 시스템(기기 설정을 따름). 고른 값은 이 브라우저에만
// 둔다(localStorage). 그리기 전에 적용하려고 <head>에서 바로 읽는다(defer 없음).
(function () {
  var KEY = "oax-theme";
  var MODES = ["light", "dark", "system"];
  var root = document.documentElement;

  function stored() {
    try {
      var mode = localStorage.getItem(KEY);
      return MODES.indexOf(mode) >= 0 ? mode : "light";
    } catch (error) {
      return "light";
    }
  }

  function apply(mode) {
    // 시스템: data-theme을 지우면 app.css의 prefers-color-scheme 규칙이 기기 설정을 따른다.
    if (mode === "system") {
      root.removeAttribute("data-theme");
    } else {
      root.setAttribute("data-theme", mode);
    }
  }

  apply(stored());

  document.addEventListener("DOMContentLoaded", function () {
    var selects = document.querySelectorAll("[data-theme-select]");
    selects.forEach(function (select) {
      select.value = stored();
      select.addEventListener("change", function () {
        try {
          localStorage.setItem(KEY, select.value);
        } catch (error) {
          // 저장하지 못해도 지금 화면에는 적용한다.
        }
        apply(select.value);
        selects.forEach(function (other) {
          other.value = select.value;
        });
      });
    });
  });
})();
