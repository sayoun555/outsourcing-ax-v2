"""제안서 템플릿 관리 화면(설계 E12 · A-R21 · S5 · S6, ADR-060).

템플릿 파일(`data/templates/<이름>.md`)을 목록 · 보기 · 고치기 · 새로 만들기 · 지우기 한다. 이름은
저장소가 경로로 쓰기 전에 검사해서 경로 조작(`../`)이 들 자리가 없다. 상태를 바꾸는 요청은 앱의
Origin 검사(D20)를 지난다. 고칠 때는 화면이 본 글의 지문을 함께 보내, 그사이 파일이 바뀌었으면
409로 거부한다(S1과 같은 규칙).
"""

from typing import Annotated

from fastapi import APIRouter, Form, Request, Response
from fastapi.responses import RedirectResponse

from oax.application.template_rename import delete_template, rename_template
from oax.application.templates import (
    ProposalTemplate,
    TemplateChangedError,
    TemplateError,
    TemplateStore,
    check_template_text,
)
from oax.settings import Settings
from oax.web.render import templates

router = APIRouter()


def _store(request: Request) -> TemplateStore:
    settings: Settings = request.app.state.settings
    return TemplateStore(settings.templates_dir)


def _page(
    request: Request, name: str, context: dict[str, object], status_code: int = 200
) -> Response:
    return templates.TemplateResponse(
        request, name, {"active": "templates", **context}, status_code=status_code
    )


@router.get("/templates")
def template_list(request: Request) -> Response:
    store = _store(request)
    settings: Settings = request.app.state.settings
    items = []
    for name in store.names():
        try:
            text = store.read(name).text
        except TemplateError:
            items.append({"name": name, "preview": "읽을 수 없는 파일(UTF-8 아님)", "chars": 0})
            continue
        first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
        items.append({"name": name, "preview": first_line[:80], "chars": len(text)})
    return _page(
        request, "templates.html", {"items": items, "default_template": settings.default_template}
    )


@router.get("/templates/new")
def template_new(request: Request) -> Response:
    return _page(request, "template_edit.html", {"template": None, "error": None})


@router.post("/templates")
def template_create(
    request: Request, name: Annotated[str, Form()], text: Annotated[str, Form()]
) -> Response:
    template = ProposalTemplate(name.strip(), text)
    try:
        _store(request).write(template, create=True)
    except TemplateError as error:
        return _page(
            request,
            "template_edit.html",
            {"template": None, "error": str(error), "name": name, "text": text},
            status_code=400,
        )
    return RedirectResponse(f"/templates/{template.name}", status_code=303)


@router.get("/templates/{name}")
def template_view(request: Request, name: str) -> Response:
    try:
        template = _store(request).read(name)
    except TemplateError as error:
        return _page(request, "error.html", {"message": str(error)}, status_code=404)
    return _page(request, "template_edit.html", {"template": template, "error": None})


@router.post("/templates/{name}")
def template_save(
    request: Request,
    name: str,
    text: Annotated[str, Form()],
    base_hash: Annotated[str, Form()],
    new_name: Annotated[str, Form()] = "",
) -> Response:
    """내용을 고치고, 이름 칸이 바뀌었으면 이름도 바꾼다(ADR-064)."""
    settings: Settings = request.app.state.settings
    store = _store(request)
    target = new_name.strip() or name
    try:
        # 글을 먼저 검사하고, 이름을 바꾼 뒤 글을 쓴다. 어느 검사에서 막혀도 아무것도 바뀌지 않는다.
        check_template_text(text)
        if target != name:
            rename_template(
                request.app.state.engine,
                store,
                name,
                target,
                base_hash=base_hash,
                default_template=settings.default_template,
            )
        store.write(ProposalTemplate(target, text), create=False, base_hash=base_hash)
    except TemplateChangedError as error:
        return _page(request, "error.html", {"message": str(error)}, status_code=409)
    except TemplateError as error:
        return _page(
            request,
            "template_edit.html",
            {
                "template": ProposalTemplate(name, text),
                "error": str(error),
                "new_name": target,
                # 화면이 처음 본 글의 지문을 그대로 둔다. 보낸 글의 지문으로 바꾸면 다시 보낼 때
                # "다른 곳에서 바뀜"으로 잘못 막힌다.
                "base_hash": base_hash,
            },
            status_code=400,
        )
    return RedirectResponse(f"/templates/{target}", status_code=303)


@router.post("/templates/{name}/delete")
def template_delete(
    request: Request, name: str, base_hash: Annotated[str, Form()] = ""
) -> Response:
    settings: Settings = request.app.state.settings
    try:
        delete_template(
            request.app.state.engine,
            _store(request),
            name,
            base_hash=base_hash,
            default_template=settings.default_template,
        )
    except TemplateChangedError as error:
        return _page(request, "error.html", {"message": str(error)}, status_code=409)
    except TemplateError as error:
        return _page(request, "error.html", {"message": str(error)}, status_code=409)
    return RedirectResponse("/templates", status_code=303)
