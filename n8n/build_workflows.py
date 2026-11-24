"""n8n 흐름 JSON을 만든다(ADR-079). `uv run python n8n/build_workflows.py`로 `n8n/workflows/`를 다시 쓴다.

흐름 JSON을 손으로 고치지 않고 이 파일을 고친다. 노드 · 연결 id는 이름에서 만든 값이라 다시 만들어도
같다(바뀐 곳만 diff에 보인다). 판단(결재 · 제출)은 oax가 하고, 흐름은 받은 사실을 나르기만 한다.
AI 노드는 쓰지 않는다(구독 CLI만, COMMON §2).
"""

import json
import sys
import uuid
from pathlib import Path
from typing import Any

NAMESPACE = uuid.UUID("6f1d2a8e-7c3b-4e5a-9b0c-1d2e3f405162")
OAX_URL = "http://127.0.0.1:8790"
TIMEZONE = "Asia/Seoul"

# 자격 증명: n8n에서 이 이름으로 만든다(n8n/README.md).
CREDENTIALS = {
    "webhook": ("httpHeaderAuth", "oax 웹훅 토큰"),
    "api": ("httpHeaderAuth", "oax API 토큰"),
    "smtp": ("smtp", "메일 보내기"),
    "imap": ("imap", "메일 받기"),
    "discord": ("discordWebhookApi", "디스코드 웹훅"),
    "calendar": ("googleCalendarOAuth2Api", "구글 캘린더"),
    "notion": ("notionApi", "노션"),
}

CONFIG_JS = """// ── 여기만 고친다 ───────────────────────────────
const CONFIG = {
  mail_from: 'oax@example.com',      // 메일 보내기(SMTP) 주소
  mail_to: 'you@example.com',        // 알림 받을 주소
  calendar_id: 'primary',            // 구글 캘린더 id(기본 캘린더는 primary)
  notion_database_id: 'NOTION_DATABASE_ID',  // 노션 지원 이력 DB id
};
// ────────────────────────────────────────────────
const LABELS = { wishket: '위시켓', freemoa: '프리모아' };
"""


def _id(*parts: str) -> str:
    return str(uuid.uuid5(NAMESPACE, "/".join(parts)))


def credential(key: str) -> dict[str, Any]:
    kind, name = CREDENTIALS[key]
    return {kind: {"id": _id("credential", key), "name": name}}


def node(
    workflow: str,
    name: str,
    kind: str,
    version: float,
    position: tuple[int, int],
    parameters: dict[str, Any],
    **extra: Any,
) -> dict[str, Any]:
    return {
        "id": _id(workflow, name),
        "name": name,
        "type": f"n8n-nodes-base.{kind}",
        "typeVersion": version,
        "position": list(position),
        "parameters": parameters,
        **extra,
    }


def code(workflow: str, name: str, position: tuple[int, int], js: str) -> dict[str, Any]:
    return node(workflow, name, "code", 2, position, {"jsCode": js})


def mail(workflow: str, name: str, position: tuple[int, int]) -> dict[str, Any]:
    return node(
        workflow,
        name,
        "emailSend",
        2.1,
        position,
        {
            "fromEmail": "={{ $json.mail_from }}",
            "toEmail": "={{ $json.mail_to }}",
            "subject": "={{ $json.subject }}",
            "emailFormat": "text",
            "text": "={{ $json.text }}",
            "options": {"appendAttribution": False},
        },
        credentials=credential("smtp"),
    )


def discord(workflow: str, name: str, position: tuple[int, int]) -> dict[str, Any]:
    return node(
        workflow,
        name,
        "discord",
        2,
        position,
        {"authentication": "webhook", "content": "={{ $json.content }}", "options": {}},
        credentials=credential("discord"),
    )


def oax_call(
    workflow: str,
    name: str,
    position: tuple[int, int],
    method: str,
    path: str,
    body: str | None = None,
) -> dict[str, Any]:
    """oax `/api` 부르기(Bearer 토큰). 실패해도 다음 노드가 보고 알린다."""
    parameters: dict[str, Any] = {
        "method": method,
        "url": f"={OAX_URL}{path}",
        "authentication": "genericCredentialType",
        "genericAuthType": "httpHeaderAuth",
        "options": {
            "timeout": 15000,
            "response": {"response": {"neverError": True, "fullResponse": True}},
        },
    }
    if body is not None:
        parameters.update({"sendBody": True, "specifyBody": "json", "jsonBody": body})
    return node(
        workflow,
        name,
        "httpRequest",
        4.2,
        position,
        parameters,
        credentials=credential("api"),
        onError="continueRegularOutput",
    )


def google_or_notion(
    workflow: str,
    name: str,
    position: tuple[int, int],
    *,
    service: str,
    method: str,
    url: str,
    body: str | None = None,
) -> dict[str, Any]:
    """구글 캘린더 · 노션 API를 n8n 자격 증명으로 부른다. 이미 있음 · 없음(409 · 404)은 넘어간다."""
    kind = CREDENTIALS[service][0]
    parameters: dict[str, Any] = {
        "method": method,
        "url": url,
        "authentication": "predefinedCredentialType",
        "nodeCredentialType": kind,
        "options": {"response": {"response": {"neverError": True}}},
    }
    if service == "notion":
        parameters.update(
            {
                "sendHeaders": True,
                "headerParameters": {
                    "parameters": [{"name": "Notion-Version", "value": "2022-06-28"}]
                },
            }
        )
    if body is not None:
        parameters.update({"sendBody": True, "specifyBody": "json", "jsonBody": body})
    return node(
        workflow,
        name,
        "httpRequest",
        4.2,
        position,
        parameters,
        credentials=credential(service),
        onError="continueRegularOutput",
    )


def switch(workflow: str, name: str, position: tuple[int, int], outputs: int) -> dict[str, Any]:
    return node(
        workflow,
        name,
        "switch",
        3.2,
        position,
        {"mode": "expression", "numberOutputs": outputs, "output": "={{ $json.route }}"},
    )


def schedule(workflow: str, name: str, position: tuple[int, int], cron: str) -> dict[str, Any]:
    return node(
        workflow,
        name,
        "scheduleTrigger",
        1.2,
        position,
        {"rule": {"interval": [{"field": "cronExpression", "expression": cron}]}},
    )


def workflow(
    name: str, nodes: list[dict[str, Any]], links: list[tuple[str, str, int]]
) -> dict[str, Any]:
    """links: (보내는 노드, 받는 노드, 보내는 노드의 출력 번호)."""
    connections: dict[str, Any] = {}
    for source, target, output in links:
        outputs = connections.setdefault(source, {"main": []})["main"]
        while len(outputs) <= output:
            outputs.append([])
        outputs[output].append({"node": target, "type": "main", "index": 0})
    return {
        "id": _id("workflow", name)[:16].replace("-", ""),
        "name": name,
        "nodes": nodes,
        "connections": connections,
        "settings": {"executionOrder": "v1", "timezone": TIMEZONE},
        "active": False,
        "pinData": {},
        "tags": [],
        "meta": {"templateCredsSetupCompleted": False},
    }


# ── 1. oax 사건 ──────────────────────────────────────────────────────────────

EVENTS_JS = (
    CONFIG_JS
    + """const OUTCOMES = {
  submitted: '제출함', already_applied: '이미 지원돼 있음', not_submitted: '제출 안 함',
  failed: '실패', self: '직접 지원',
};
const RESULTS = { submitted: '제출함', meeting: '미팅', won: '수주', lost: '탈락', no_response: '응답 없음' };
const ROUTE = { mail: 0, discord: 1, calendar_add: 2, calendar_remove: 3, notion_add: 4, notion_result: 5 };
const out = [];
const push = (route, fields) => out.push({ json: { route, ...CONFIG, ...fields } });
const line = (j) => `- [${LABELS[j.site] || j.site}] ${j.title}`
  + (j.score != null ? ` · 적합도 ${Math.round(j.score)}` : '')
  + (j.deadline ? ` · 마감 ${j.deadline}` : '') + ` — ${j.link}`;
const sendMail = (subject, text) => push(ROUTE.mail, { subject: `[oax] ${subject}`, text });
const alert = (text) => push(ROUTE.discord, { content: text.slice(0, 1900) });
const eventId = (id) => `oajob${id}`;   // 구글 캘린더 일정 id(a~v · 숫자만)
const nextDay = (day) => { const t = new Date(`${day}T00:00:00Z`); t.setUTCDate(t.getUTCDate() + 1); return t.toISOString().slice(0, 10); };

for (const item of $input.all()) {
  const e = item.json.body || item.json;
  const jobs = e.jobs || [];
  const d = e.detail || {};
  const list = jobs.map(line).join('\\n');
  switch (e.event) {
    case 'jobs.collected':
      sendMail(`새 공고 ${jobs.length}건(${LABELS[d.site] || d.site})`, list);
      break;
    case 'jobs.need_approval':
      sendMail(`결재 필요 ${jobs.length}건`, list);
      for (const j of jobs) {
        if (!j.deadline) continue;
        push(ROUTE.calendar_add, {
          event_id: eventId(j.id), summary: `[oax] 마감: ${j.title}`,
          description: `${j.link}\\noax#${j.id}`, start: j.deadline, end: nextDay(j.deadline),
        });
      }
      break;
    case 'draft.ready':
      sendMail(`제안서 초안 완성 ${jobs.length}건`, list);
      break;
    case 'apply.result': {
      const j = jobs[0];
      if (!j) break;
      const outcome = OUTCOMES[d.outcome] || d.outcome;
      const text = `${line(j)}\\n결과: ${outcome}` + (d.reason ? `(${d.reason})` : '');
      if (d.outcome === 'failed' || d.outcome === 'not_submitted') {
        alert(`⚠️ 자동 지원 ${outcome}\\n${text}`);
        sendMail(`자동 지원 ${outcome}: ${j.title}`, text);
      } else {
        sendMail(`지원 ${outcome}: ${j.title}`, text);
        push(ROUTE.calendar_remove, { event_id: eventId(j.id) });
        push(ROUTE.notion_add, {
          job: j, outcome, bid_price_won: d.bid_price_won ?? null,
          applied_on: String(e.sent_at || '').slice(0, 10),
        });
      }
      break;
    }
    case 'job.failed': {
      const j = jobs[0];
      if (!j) break;
      const text = `${line(j)}\\n단계: ${d.stage} · 이유: ${d.reason}`;
      alert(`⚠️ 처리 실패\\n${text}`);
      sendMail(`처리 실패: ${j.title}`, text);
      break;
    }
    case 'job.closed':
      for (const j of jobs) push(ROUTE.calendar_remove, { event_id: eventId(j.id) });
      break;
    case 'application.result': {
      const j = jobs[0];
      if (!j) break;
      const result = RESULTS[d.result] || d.result;
      sendMail(`수주 결과 ${result}: ${j.title}`, `${line(j)}\\n결과: ${result}`);
      push(ROUTE.notion_result, { oax_id: j.id, result });
      break;
    }
    case 'site.login_failed':
      alert(`🔒 ${LABELS[d.site] || d.site} 로그인 실패 — 그 사이트 수집이 멈췄다. 비밀번호를 고치고 oax를 다시 띄운다`);
      sendMail(`${LABELS[d.site] || d.site} 로그인 실패`, '비밀번호를 고치고 oax 서비스를 다시 띄운다(uv run oax service install).');
      break;
  }
}
return out;
"""
)

NOTION_ADD_BODY = """={{ JSON.stringify({
  parent: { database_id: $json.notion_database_id },
  properties: {
    '이름': { title: [{ text: { content: $json.job.title } }] },
    'oax ID': { number: $json.job.id },
    '사이트': { select: { name: { wishket: '위시켓', freemoa: '프리모아' }[$json.job.site] || $json.job.site } },
    '상태': { select: { name: $json.outcome } },
    '지원일': { date: { start: $json.applied_on } },
    '금액': { number: $json.bid_price_won },
    '결재 화면': { url: $json.job.link },
    '공고': { url: $json.job.site_url },
  },
}) }}"""

PICK_PAGE_JS = """const out = [];
for (const item of $input.all()) {
  const page = (item.json.results || [])[0];
  const asked = $('사건 나누기').all().find((i) => i.json.route === 5);
  if (page && asked) out.push({ json: { page_id: page.id, result: asked.json.result } });
}
return out;
"""


def events_workflow() -> dict[str, Any]:
    w = "oax 사건"
    nodes = [
        node(
            w,
            "oax 웹훅",
            "webhook",
            2,
            (0, 300),
            {
                "httpMethod": "POST",
                "path": "oax-events",
                "authentication": "headerAuth",
                "responseMode": "onReceived",
                "options": {},
            },
            credentials=credential("webhook"),
            webhookId=_id(w, "webhook"),
        ),
        code(w, "사건 나누기", (220, 300), EVENTS_JS),
        switch(w, "어디로", (440, 300), 6),
        mail(w, "메일", (700, 0)),
        discord(w, "디스코드(휴대폰 알림)", (700, 150)),
        google_or_notion(
            w,
            "캘린더에 마감일",
            (700, 300),
            service="calendar",
            method="POST",
            url="=https://www.googleapis.com/calendar/v3/calendars/{{ encodeURIComponent($json.calendar_id) }}/events",
            body="={{ JSON.stringify({ id: $json.event_id, summary: $json.summary, description: $json.description, start: { date: $json.start }, end: { date: $json.end } }) }}",
        ),
        google_or_notion(
            w,
            "캘린더에서 지우기",
            (700, 450),
            service="calendar",
            method="DELETE",
            url="=https://www.googleapis.com/calendar/v3/calendars/{{ encodeURIComponent($json.calendar_id) }}/events/{{ $json.event_id }}",
        ),
        google_or_notion(
            w,
            "노션 지원 이력",
            (700, 600),
            service="notion",
            method="POST",
            url="https://api.notion.com/v1/pages",
            body=NOTION_ADD_BODY,
        ),
        google_or_notion(
            w,
            "노션에서 찾기",
            (700, 750),
            service="notion",
            method="POST",
            url="=https://api.notion.com/v1/databases/{{ $json.notion_database_id }}/query",
            body="={{ JSON.stringify({ filter: { property: 'oax ID', number: { equals: $json.oax_id } } }) }}",
        ),
        code(w, "고칠 페이지", (920, 750), PICK_PAGE_JS),
        google_or_notion(
            w,
            "노션 결과 고치기",
            (1140, 750),
            service="notion",
            method="PATCH",
            url="=https://api.notion.com/v1/pages/{{ $json.page_id }}",
            body="={{ JSON.stringify({ properties: { '결과': { select: { name: $json.result } } } }) }}",
        ),
    ]
    links = [
        ("oax 웹훅", "사건 나누기", 0),
        ("사건 나누기", "어디로", 0),
        ("어디로", "메일", 0),
        ("어디로", "디스코드(휴대폰 알림)", 1),
        ("어디로", "캘린더에 마감일", 2),
        ("어디로", "캘린더에서 지우기", 3),
        ("어디로", "노션 지원 이력", 4),
        ("어디로", "노션에서 찾기", 5),
        ("노션에서 찾기", "고칠 페이지", 0),
        ("고칠 페이지", "노션 결과 고치기", 0),
    ]
    return workflow(w, nodes, links)


# ── 2. 아침 결재 요약 ────────────────────────────────────────────────────────

DIGEST_JS = (
    CONFIG_JS
    + """const res = $input.first().json;
if (res.statusCode !== 200 || !res.body || !res.body.ok) {
  return [{ json: { route: 1, ...CONFIG, content: `⚠️ oax 아침 요약을 못 만들었다(${res.statusCode || 'oax 응답 없음'})` } }];
}
const jobs = res.body.jobs || [];
if (jobs.length === 0) return [];
const fmt = (j) => `- [${LABELS[j.site] || j.site}] ${j.title}`
  + (j.days_left != null ? ` · 마감 D-${j.days_left}` : '') + ` — ${j.link}`;
const urgent = jobs.filter((j) => j.days_left != null && j.days_left <= 1);
const out = [{ json: { route: 0, ...CONFIG, subject: `[oax] 오늘 결재할 공고 ${jobs.length}건`, text: jobs.map(fmt).join('\\n') } }];
if (urgent.length) out.push({ json: { route: 1, ...CONFIG, content: `⏰ 마감 임박 ${urgent.length}건\\n` + urgent.map(fmt).join('\\n') } });
return out;
"""
)


def digest_workflow() -> dict[str, Any]:
    w = "oax 아침 결재 요약"
    nodes = [
        schedule(w, "매일 8시 30분", (0, 300), "30 8 * * *"),
        oax_call(w, "결재 대기 가져오기", (220, 300), "GET", "/api/pending"),
        code(w, "요약 만들기", (440, 300), DIGEST_JS),
        switch(w, "어디로", (660, 300), 2),
        mail(w, "메일", (880, 200)),
        discord(w, "디스코드(마감 임박)", (880, 400)),
    ]
    links = [
        ("매일 8시 30분", "결재 대기 가져오기", 0),
        ("결재 대기 가져오기", "요약 만들기", 0),
        ("요약 만들기", "어디로", 0),
        ("어디로", "메일", 0),
        ("어디로", "디스코드(마감 임박)", 1),
    ]
    return workflow(w, nodes, links)


# ── 3. 주간 보고 ─────────────────────────────────────────────────────────────

WEEKLY_JS = (
    CONFIG_JS
    + """const res = $input.first().json;
if (res.statusCode !== 200 || !res.body || !res.body.ok) {
  return [{ json: { ...CONFIG, subject: '[oax] 주간 보고 실패', text: `oax 응답: ${res.statusCode || '없음'}` } }];
}
const s = res.body;
const won = (n) => (n == null ? '모름' : `${Math.round(n / 10000).toLocaleString('ko-KR')}만 원`);
const sites = Object.entries(s.new_jobs || {}).map(([k, v]) => `${LABELS[k] || k} ${v}`).join(' · ') || '없음';
const results = Object.entries(s.results || {}).map(([k, v]) => `${k} ${v}`).join(' · ') || '없음';
const skills = (s.market.top_skills || []).map((x) => `${x.skill}(${x.count})`).join(', ') || '없음';
const text = [
  `기간: ${s.since} ~ ${s.until}`,
  `새 공고: ${sites}`,
  `지금 결재 대기: ${s.waiting_jobs}건`,
  `지원: ${s.submitted}건 · 결과: ${results}`,
  `시장: 공고 ${s.market.listings}건 · 예산 중앙값 ${won(s.market.median_budget_won)} · 기간 중앙값 ${s.market.median_period_days ?? '모름'}일`,
  `많이 찾는 기술: ${skills}`,
  `대시보드: ${s.link}`,
].join('\\n');
return [{ json: { ...CONFIG, subject: `[oax] 주간 보고 ${s.until}`, text } }];
"""
)


def weekly_workflow() -> dict[str, Any]:
    w = "oax 주간 보고"
    nodes = [
        schedule(w, "매주 월요일 9시", (0, 300), "0 9 * * 1"),
        oax_call(w, "지난 7일 숫자", (220, 300), "GET", "/api/summary?days=7"),
        code(w, "보고 쓰기", (440, 300), WEEKLY_JS),
        mail(w, "메일", (660, 300)),
    ]
    links = [
        ("매주 월요일 9시", "지난 7일 숫자", 0),
        ("지난 7일 숫자", "보고 쓰기", 0),
        ("보고 쓰기", "메일", 0),
    ]
    return workflow(w, nodes, links)


# ── 4. 상태 감시 ─────────────────────────────────────────────────────────────

HEALTH_JS = (
    CONFIG_JS
    + """// 문제가 새로 생기거나 바뀔 때, 그리고 나았을 때만 알린다(10분마다 같은 알림을 되풀이하지 않는다).
const res = $input.first().json;
const state = $getWorkflowStaticData('global');
let problems;
if (res.statusCode !== 200 || !res.body) problems = [`oax가 응답하지 않는다(${res.statusCode || '연결 안 됨'})`];
else problems = res.body.problems || [];
const key = problems.join('|');
if (key === (state.last || '')) return [];
state.last = key;
const text = problems.length
  ? `🚨 oax 상태 이상\\n` + problems.map((p) => `- ${p}`).join('\\n')
  : '✅ oax 정상으로 돌아왔다';
return [
  { json: { route: 0, ...CONFIG, subject: problems.length ? '[oax] 상태 이상' : '[oax] 정상 복구', text } },
  { json: { route: 1, ...CONFIG, content: text } },
];
"""
)


def health_workflow() -> dict[str, Any]:
    w = "oax 상태 감시"
    nodes = [
        schedule(w, "10분마다", (0, 300), "*/10 * * * *"),
        oax_call(w, "oax 상태", (220, 300), "GET", "/api/health"),
        code(w, "바뀐 것만", (440, 300), HEALTH_JS),
        switch(w, "어디로", (660, 300), 2),
        mail(w, "메일", (880, 200)),
        discord(w, "디스코드", (880, 400)),
    ]
    links = [
        ("10분마다", "oax 상태", 0),
        ("oax 상태", "바뀐 것만", 0),
        ("바뀐 것만", "어디로", 0),
        ("어디로", "메일", 0),
        ("어디로", "디스코드", 1),
    ]
    return workflow(w, nodes, links)


# ── 5. DB 백업 ───────────────────────────────────────────────────────────────

BACKUP_JS = (
    CONFIG_JS
    + """const res = $input.first().json;
if (res.statusCode === 200 && res.body && res.body.ok) return [];
return [{ json: { ...CONFIG, content: `⚠️ oax DB 백업 실패(${res.statusCode || 'oax 응답 없음'})` } }];
"""
)


def backup_workflow() -> dict[str, Any]:
    w = "oax DB 백업"
    nodes = [
        schedule(w, "매일 새벽 3시", (0, 300), "0 3 * * *"),
        oax_call(
            w, "백업하기", (220, 300), "POST", "/api/backup", body="={{ JSON.stringify({}) }}"
        ),
        code(w, "실패만", (440, 300), BACKUP_JS),
        discord(w, "디스코드", (660, 300)),
    ]
    links = [("매일 새벽 3시", "백업하기", 0), ("백업하기", "실패만", 0), ("실패만", "디스코드", 0)]
    return workflow(w, nodes, links)


# ── 6. 메일로 공고 등록 ──────────────────────────────────────────────────────

INTAKE_JS = (
    CONFIG_JS
    + """// 제목이 [oax]로 시작하는 메일: 본문의 첫 위시켓 · 프리모아 주소와 본문 글로 공고를 등록한다.
const out = [];
for (const item of $input.all()) {
  const text = String(item.json.text || '');
  const match = text.match(/https?:\\/\\/(?:www\\.)?(?:wishket\\.com|freemoa\\.net)\\/[^\\s<>"]+/);
  if (!match) {
    out.push({ json: { ...CONFIG, skip: true, subject: '[oax] 등록 못 함', text: '메일 본문에 위시켓 · 프리모아 공고 주소가 없다.' } });
    continue;
  }
  out.push({ json: { ...CONFIG, url: match[0], body: text.replace(match[0], '').trim() } });
}
return out;
"""
)

INTAKE_REPLY_JS = (
    CONFIG_JS
    + """const out = [];
for (const item of $input.all()) {
  const res = item.json;
  const ok = res.statusCode === 200 || res.statusCode === 201;
  const body = res.body || {};
  out.push({ json: { ...CONFIG,
    subject: ok ? `[oax] 공고 ${body.created ? '등록' : '이미 있음'} #${body.job_id}` : '[oax] 등록 못 함',
    text: ok ? body.link : (body.error || `oax 응답 ${res.statusCode || '없음'}`),
  } });
}
return out;
"""
)


def intake_workflow() -> dict[str, Any]:
    w = "oax 메일로 공고 등록"
    nodes = [
        node(
            w,
            "공고 메일",
            "emailReadImap",
            2,
            (0, 300),
            {
                "mailbox": "INBOX",
                "postProcessAction": "read",
                "format": "simple",
                "options": {"customEmailConfig": '["UNSEEN", ["SUBJECT", "[oax]"]]'},
            },
            credentials=credential("imap"),
        ),
        code(w, "주소 찾기", (220, 300), INTAKE_JS),
        node(
            w,
            "찾았나",
            "switch",
            3.2,
            (440, 300),
            {"mode": "expression", "numberOutputs": 2, "output": "={{ $json.skip ? 1 : 0 }}"},
        ),
        oax_call(
            w,
            "oax에 등록",
            (660, 200),
            "POST",
            "/api/jobs",
            body="={{ JSON.stringify({ url: $json.url, body: $json.body }) }}",
        ),
        code(w, "답장 쓰기", (880, 200), INTAKE_REPLY_JS),
        mail(w, "답장", (1100, 300)),
    ]
    links = [
        ("공고 메일", "주소 찾기", 0),
        ("주소 찾기", "찾았나", 0),
        ("찾았나", "oax에 등록", 0),
        ("찾았나", "답장", 1),
        ("oax에 등록", "답장 쓰기", 0),
        ("답장 쓰기", "답장", 0),
    ]
    return workflow(w, nodes, links)


# ── 7. 바로 돌리기(폼) ───────────────────────────────────────────────────────

CONTROL_JS = """const choice = $input.first().json['할 일'];
const table = {
  '처리 지금 돌리기': { path: '/api/process', body: {} },
  '프리모아 지금 수집': { path: '/api/collect', body: { site: 'freemoa' } },
  '위시켓 지금 수집': { path: '/api/collect', body: { site: 'wishket' } },
};
const picked = table[choice];
if (!picked) return [];
return [{ json: picked }];
"""


def control_workflow() -> dict[str, Any]:
    w = "oax 바로 돌리기"
    nodes = [
        node(
            w,
            "oax 바로 돌리기 폼",
            "formTrigger",
            2.2,
            (0, 300),
            {
                "formTitle": "oax 바로 돌리기",
                "formDescription": "결과는 메일 · 디스코드 알림으로 온다.",
                "formFields": {
                    "values": [
                        {
                            "fieldLabel": "할 일",
                            "fieldType": "dropdown",
                            "fieldOptions": {
                                "values": [
                                    {"option": "처리 지금 돌리기"},
                                    {"option": "프리모아 지금 수집"},
                                    {"option": "위시켓 지금 수집"},
                                ]
                            },
                            "requiredField": True,
                        }
                    ]
                },
                "options": {},
            },
            webhookId=_id(w, "form"),
        ),
        code(w, "고른 일", (220, 300), CONTROL_JS),
        oax_call(
            w,
            "oax에 시키기",
            (440, 300),
            "POST",
            "={{ $json.path }}",
            body="={{ JSON.stringify($json.body) }}",
        ),
    ]
    nodes[2]["parameters"]["url"] = f"={OAX_URL}{{{{ $json.path }}}}"
    links = [("oax 바로 돌리기 폼", "고른 일", 0), ("고른 일", "oax에 시키기", 0)]
    return workflow(w, nodes, links)


# ── 8. 흐름 실패 알림 ────────────────────────────────────────────────────────

ERROR_JS = (
    CONFIG_JS
    + """const e = $input.first().json;
const name = (e.workflow && e.workflow.name) || '알 수 없는 흐름';
const message = (e.execution && e.execution.error && e.execution.error.message) || '이유 없음';
const node = (e.execution && e.execution.lastNodeExecuted) || '';
const text = `🧯 n8n 흐름 실패: ${name}` + (node ? ` · ${node}` : '') + `\\n${String(message).slice(0, 300)}`;
return [
  { json: { route: 0, ...CONFIG, subject: `[oax] n8n 흐름 실패: ${name}`, text } },
  { json: { route: 1, ...CONFIG, content: text } },
];
"""
)


def error_workflow() -> dict[str, Any]:
    w = "oax n8n 실패 알림"
    nodes = [
        node(w, "흐름이 실패하면", "errorTrigger", 1, (0, 300), {}),
        code(w, "알림 쓰기", (220, 300), ERROR_JS),
        switch(w, "어디로", (440, 300), 2),
        mail(w, "메일", (660, 200)),
        discord(w, "디스코드", (660, 400)),
    ]
    links = [
        ("흐름이 실패하면", "알림 쓰기", 0),
        ("알림 쓰기", "어디로", 0),
        ("어디로", "메일", 0),
        ("어디로", "디스코드", 1),
    ]
    return workflow(w, nodes, links)


WORKFLOWS = {
    "01-oax-events.json": events_workflow,
    "02-morning-digest.json": digest_workflow,
    "03-weekly-report.json": weekly_workflow,
    "04-health-watch.json": health_workflow,
    "05-db-backup.json": backup_workflow,
    "06-mail-intake.json": intake_workflow,
    "07-run-now-form.json": control_workflow,
    "08-error-alert.json": error_workflow,
}


def build(output_dir: Path) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for file_name, make in WORKFLOWS.items():
        path = output_dir / file_name
        path.write_text(json.dumps(make(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        written.append(path)
    return written


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("workflows")
    for path in build(target):
        print(path)
