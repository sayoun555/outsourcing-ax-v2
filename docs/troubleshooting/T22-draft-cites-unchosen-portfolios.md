# T22. 고른 포트폴리오로 초안을 만들어도 고르지 않은 프로젝트 경험이 본문에 들어갔다 (ADR-160)

## 1. 배경

- 공고 화면에서 포트폴리오를 체크하고 초안 단추를 누르면, 체크한 것만 지원서에 붙고 AI는 다시 고르지 않는다(ADR-130 · ADR-158).
- 제안서 본문은 따로 고른 **경력 사실**(근거)을 인용해 쓴다.
  - 근거는 공고 요구 → 온톨로지 경로, 검색, 늘 넣는 사실(`OAX_PROPOSAL_ALWAYS_FACTS`)로 모은다(`gather_evidence`).
  - 포트폴리오마다 관련 사실이 묶여 있다(`portfolios.yaml`의 facts).

## 2. 현상

사용자(2026-12-04): "아니 이상한데 고른걸로 초안 만들기 버튼 계속 선택도 안한 포폴이 들어가고".

운영 DB(읽기 전용): 사람이 고른 제안서마다, 경력 문장이 인용한 사실이 어느 포트폴리오에 묶였는지 셌다.
```
제안서 77 공고 50 고름 ['codee-learning', 'godsungbee', 'jjikgo-money', 'obzee-ux']
   고른 것 밖 사실 ['event-mobile-webapp→chulga-seed']
제안서 76 공고 64 고름 ['codee-learning', 'godsungbee', 'jjikgo-money', 'lms-platform', 'project-portfolio']
   고른 것 밖 사실 ['event-mobile-webapp→chulga-seed', 'insurance-doc-review-tool→insurance-doc-review']
```
제안서 73~76(공고 64)이 모두 고르지 않은 출가씨앗 · 보험 안내자료 검토 경험을 인용했다.

## 3. 조사 과정

1. **가설: 화면이 체크하지 않은 것을 보낸다.**
   - 실험 1: 최근 초안 요청의 `portfolio_ids`와 그 뒤 제안서의 붙은 포트폴리오를 견줬다. 모두 같았다.
   - 실험 2: 운영 DB 사본으로 공고 화면을 그려 체크박스를 셌다. 중복도 없고 모두 같은 폼에 붙어 있었다.
     ```
     공고 56 상태 DRAFTED 체크박스 10개 폼 ['decision-form'] 미리 체크 ['chulga-seed', 'codee-learning', 'lms-platform'] 중복 []
     ```
   - 결과: 틀렸다. 붙는 포트폴리오는 체크한 그대로였다.
2. **가설: "들어가고"는 본문이 말하는 프로젝트다.**
   - 실험: 공고 64 제안서 75의 경력 문장을 봤다. "출가씨앗에서 Next.js와 Supabase 기반의 모바일 웹앱 … 납품한 경험이 있어"
   - 그런데 공고 64는 출가씨앗을 고르지 않았다. 위 표처럼 인용한 사실을 포트폴리오에 맞춰 세었다.
   - 결과: 맞았다.

## 4. 원인

- `pipeline_steps._draft_work`가 근거 사실을 고를 때 사람이 고른 포트폴리오를 보지 않았다.
  - 근거는 공고 요구 · 검색으로만 골랐다.
  - 인용 검사(`draft_proposal`의 facts)도 전체 사실 그래프로 했다.
- 그래서 붙는 포트폴리오와 본문이 말하는 프로젝트가 따로 놀았다.
  - 출가씨앗(event-mobile-webapp)은 웹앱 · Supabase · 모바일 요구에 자주 걸린다.
  - 보험 안내자료 검토(insurance-doc-review-tool)는 LLM · 문서 요구에 자주 걸린다.
- 그동안 드러나지 않은 이유
  - ADR-130 시험은 "붙는 포트폴리오 = 고른 것"과 "AI가 다시 고르지 않음"만 봤다. 본문이 인용한 사실은 보지 않았다.
  - 사용자는 처음에 붙는 포트폴리오 쪽 문제로 말했고, 나도 그쪽부터 봤다(T20 · ADR-158).

## 5. 해결

- 사람이 고른 경우, 고르지 않은 포트폴리오**에만** 묶인 사실을 근거와 인용 검사 모두에서 뺀다. `portfolio_choice.facts_within`를 새로 두었다.
- 고친 뒤(`_draft_work`):
  ```python
  facts = context.facts
  if person_ids is not None:
      facts = facts_within(facts, context.catalog, portfolios, keep=context.always_facts)
  evidence, references = gather_evidence(fit, facts, hits, always=context.always_facts)
  ...
  draft = draft_proposal(budget, proposal_input, facts)
  answers, answers_failure = _answers(budget, AnswerInput(title, body, questions), facts)
  ```
- 선택마다 이유
  - **"에만 묶인" 사실만 뺀다.** 운영 포트폴리오 목록에서 사실은 여럿에 묶여 있다.
    - 주력 스택 · 디자인 스택 · 프론트 스킬 같은 공통 기술은 여러 포트폴리오에 묶인다.
    - 프로젝트 경험(event-mobile-webapp → 출가씨앗만)은 하나에만 묶인다.
    - 공통 기술은 고른 것 중 하나라도 묶였으면 둔다.
  - **어느 포트폴리오에도 안 묶인 사실은 둔다.** 팀 구성 같은 회사 사실이다.
  - **늘 넣는 사실은 둔다.** 운영 설정은 `["team-composition","app-outsourcing-two"]`다. `app-outsourcing-two`(앱 외주 2건)는 갓성비에만 묶였지만 사람이 "늘 넣는다"고 정한 것이다.
  - **인용 검사에도 같은 그래프를 쓴다.** 근거에서만 빼면 AI가 다른 길(검색 결과 · 기억)로 그 id를 인용할 수 있다. 검사에서 거부되면 한 번 다시 쓴다.
  - **커스텀 답변에도 같은 그래프를 쓴다.** 답변 지시는 검수된 사실 전체를 보여 준다.
  - **고른 포트폴리오의 경험은 근거 앞쪽에 넣는다(`own_fact_ids`).** 사용자: "이제 체크한 포폴 데이터를 가지고 하는거지?"
    - 그때까지 AI에게는 체크한 포트폴리오의 제목 · 설명만 갔다(`[추천 포트폴리오]`).
    - 그 경험 사실은 공고 요구 · 검색에 걸릴 때만 `[경력 사실]`에 들어갔다. 체크했는데 본문에 안 나올 수 있었다.
    - 그 포트폴리오에만 묶인 사실을 늘 넣는 사실 다음에 둔다. 공통 기술은 경로 · 검색으로 들어온다.
  - **AI가 고른 자동 초안은 거르지 않는다.**
    - 기존 시험 `test_draft_attaches_the_portfolios_the_ai_chose`가 깨졌다. AI가 디자인 포트폴리오만 붙였는데 본문은 더 맞는 예약 API 경험을 인용한다.
    - AI가 덜 맞는 포트폴리오를 고르면 맞는 경력까지 빠진다.
    - 사람이 고른 경우만 "이것만 말해라"는 뜻이 분명하다.

## 6. 버린 방법

| 방법 | 버린 이유 |
|---|---|
| 지시에 "고른 포트폴리오의 경험만 말한다"만 적기 | 근거로 다른 프로젝트 사실을 주면서 말하지 말라는 꼴이다. 코드가 안 막으면 섞인다 |
| AI 선택 초안까지 같은 규칙 | 맞는 경력이 빠진다(위 시험) |
| 포트폴리오에 묶인 사실은 모두 빼기 | 공통 기술(주력 스택)까지 빠져 본문이 비게 된다 |
| 늘 넣는 사실도 거르기 | 사람이 일부러 정한 설정을 덮는다 |

## 7. 확인

- `tests/test_portfolio_choice.py::test_facts_tied_only_to_unchosen_portfolios_are_left_out`
  - 묶이지 않은 것 · 공통 사실 · 늘 넣는 사실은 둔다.
  - 고르지 않은 프로젝트에만 묶인 사실은 뺀다. 다 풀면 회사 사실만 남는다.
- `tests/test_pipeline.py::test_a_person_choice_keeps_unchosen_projects_out_of_the_draft`
  - 디자인만 골랐을 때 예약 API 사실은 근거에 없다.
  - 첫 초안이 그것을 인용하면 "없는 사실 1개를 인용했다"로 거부돼 다시 쓴다.
- 기존 `test_draft_attaches_the_portfolios_the_ai_chose`(AI 선택) 그대로 통과.
- 전체 1,935개 통과.

## 8. 배운 점

- 사용자 말의 "들어가고"가 무엇에 들어가는지(지원서에 붙는 것 · 본문이 말하는 것) 먼저 가른다. 이번에는 붙는 쪽(T20)을 고친 뒤에야 본문 쪽이 드러났다.
- "사람이 고른 것을 쓴다"는 약속은 결과물 전체(붙는 것 · 본문 · 답변)에서 지켜지는지 본다.
