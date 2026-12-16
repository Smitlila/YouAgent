"""Prometheus metrics. Route labels use path templates to bound cardinality."""

from __future__ import annotations

from prometheus_client import CollectorRegistry, Counter, Histogram

REGISTRY = CollectorRegistry(auto_describe=True)

HTTP_REQUESTS = Counter(
    "youagent_http_requests_total",
    "HTTP requests by method, route template and status code.",
    ["method", "route", "status"],
    registry=REGISTRY,
)
HTTP_LATENCY = Histogram(
    "youagent_http_request_duration_seconds",
    "HTTP request latency by method and route template.",
    ["method", "route"],
    registry=REGISTRY,
)
OUTBOX_DISPATCHED = Counter(
    "youagent_outbox_dispatched_total",
    "Outbox events handed to the task queue, by topic.",
    ["topic"],
    registry=REGISTRY,
)
OUTBOX_DISPATCH_FAILURES = Counter(
    "youagent_outbox_dispatch_failures_total",
    "Outbox dispatch attempts that failed, by topic and terminal flag.",
    ["topic", "terminal"],
    registry=REGISTRY,
)
