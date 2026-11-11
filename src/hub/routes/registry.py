"""runtime 契约端点：健康检查、channel 解析、artifact 下载。

``GET /registry/resolve/{channel}`` 的响应形状由
``src/skill_hub_pull.py`` 逐字段决定，改动前先读那份客户端代码。
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import HTMLResponse

from hub import store
from hub.artifacts import ArtifactError, ArtifactStore
from hub.auth import require_read
from hub.db import session
from hub.errors import not_found
from hub.policy import assert_channel_allowed
from hub.schemas import HealthOut, ResolveOut, ResolveSkillOut

router = APIRouter(tags=["registry"])

_UI_HTML = Path(__file__).resolve().parents[1] / "ui" / "index.html"


def _base_url(request: Request) -> str:
    """artifact 的绝对前缀；必须与 runtime 的 SKILL_HUB_URL 同源。"""
    settings = request.app.state.settings
    if settings.public_url:
        return settings.public_url
    host = request.headers.get("host") or f"{request.url.hostname}:{request.url.port}"
    return f"{request.url.scheme}://{host}"


@router.get("/")
def root() -> dict[str, object]:
    """服务入口：给出人可读的导航，而不是 404。

    Hub 没有前端（Phase 0），根路径之前只返回 ``Not Found``，直接把
    8100 贴进浏览器会看起来像服务坏了。这里返回固定元信息，不涉数据。
    """
    return {
        "service": "skill-hub",
        "version": "0.1.0",
        "ui": "/ui",
        "docs": "/docs",
        "health": "/health",
        "resolve": "/registry/resolve/{channel}",
        "channels": "/api/v1/channels/{channel}",
        "artifacts": "/artifacts/{content_hash}",
        "note": "read/write endpoints need Authorization: Bearer <token>",
    }


@router.get("/ui", response_class=HTMLResponse, include_in_schema=False)
def ui_page() -> HTMLResponse:
    """单文件管理台（无构建、无 CDN）。

    页面本身不含数据，也不含 token；所有写操作由浏览器带上用户填的 token
    调 /api/v1，因此这个 GET 不需要鉴权。
    """
    html = _UI_HTML.read_text(encoding="utf-8")
    return HTMLResponse(
        content=html,
        headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/health", response_model=HealthOut)
def health(request: Request) -> HealthOut:
    settings = request.app.state.settings
    try:
        with session(settings.db_path) as conn:
            conn.execute("SELECT 1").fetchone()
    except Exception as exc:  # pragma: no cover - 只在磁盘故障时触发
        return HealthOut(status="degraded", db=f"error: {exc.__class__.__name__}")
    return HealthOut(status="ok", db="ok")


@router.get(
    "/registry/resolve/{channel}",
    response_model=ResolveOut,
    dependencies=[Depends(require_read)],
)
def resolve_channel(channel: str, request: Request) -> ResolveOut:
    settings = request.app.state.settings
    assert_channel_allowed(settings, channel)
    base = _base_url(request)
    with session(settings.db_path) as conn:
        rows = store.channel_rows(conn, channel)
    skills: dict[str, ResolveSkillOut] = {}
    for row in rows:
        skills[row["skill_id"]] = ResolveSkillOut(
            semver=row["semver"],
            content_hash=row["content_hash"],
            artifact_url=f"{base}/artifacts/{row['content_hash']}",
            size_bytes=row["size_bytes"],
            projects=store.parse_projects(row["projects"]),
        )
    return ResolveOut(channel=channel, resolved_at=store.now_iso(), skills=skills)


@router.get("/artifacts/{content_hash}", dependencies=[Depends(require_read)])
def get_artifact(content_hash: str, request: Request) -> Response:
    settings = request.app.state.settings
    artifacts = ArtifactStore(settings.artifact_dir)
    try:
        data = artifacts.get(content_hash)
    except ArtifactError as exc:
        raise not_found("artifact_not_found", "artifact not found") from exc
    return Response(
        content=data,
        media_type="application/gzip",
        headers={
            "ETag": f'"{content_hash}"',
            "Cache-Control": "public, max-age=31536000, immutable",
            "Content-Disposition": f'attachment; filename="{content_hash}.tar.gz"',
            "X-Content-Type-Options": "nosniff",
        },
    )
