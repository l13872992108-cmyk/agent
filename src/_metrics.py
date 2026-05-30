"""Prometheus 出口——平台请求指标。companion 到 ``_request_timing`` /
``_request_usage`` / ``_load_metrics``。

单 uvicorn 进程（见 ``_load_metrics`` 顶部）→ prometheus_client 标准 registry
即可，无需 multiprocess 模式。指标值复用 ``_request_timing.finalize`` 的每请求
收尾，不另起遍历。

标签纪律：只放**有限集合**（entrypoint / status），**严禁** session_id / user /
原始 skill 名 / 任何内部标识符——既防泄漏（指标对 Prometheus 可读）也防基数爆炸
（每条 series ~3-4KB，无界标签直接 OOM）。tokens-by-model 留待需要时另接 usage 路径。

``/metrics`` 由 ``api.app`` 挂载，落在 ``BearerTokenMiddleware`` 之后（不在 auth
``_BYPASS_PATHS`` 内）——Prometheus 抓取须带 ``API_AUTH_TOKEN``。
"""

from __future__ import annotations

from prometheus_client import Counter, Histogram, make_asgi_app

_REQUESTS = Counter(
    "skill_requests_total", "平台请求总数", ["entrypoint", "status"],
)
_LATENCY = Histogram(
    "skill_request_seconds", "平台请求耗时（秒）", ["entrypoint"],
)


def observe_request(entrypoint: str, status: str, total_ms: int) -> None:
    """在每请求收尾处记一笔（由 ``_request_timing.finalize`` 调用）。

    永不抛——监控埋点绝不能影响请求路径（同 ``_load_metrics`` 的 no-op-safe 约定）。
    """
    try:
        _REQUESTS.labels(entrypoint=entrypoint, status=status).inc()
        _LATENCY.labels(entrypoint=entrypoint).observe(total_ms / 1000.0)
    except Exception:
        pass


# GET /metrics 的 ASGI 响应器；在 api.app 挂载。
metrics_asgi = make_asgi_app()
