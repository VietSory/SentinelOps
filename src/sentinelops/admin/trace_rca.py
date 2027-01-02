"""Conservative attribution from observed HTTP calls in external SLO incidents."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
import json
import re

from sentinelops.admin.telemetry import _is_valid_service
from sentinelops.trace_query import _attributes, _hex_id, _span_timing

MAX_TRACES = 100
MAX_SPANS = 4096


@dataclass(frozen=True)
class Span:
    trace: str
    id: str
    parent: str | None
    service: str
    kind: str
    start: int
    end: int
    method: str | None
    route: str | None
    status: int | None
    peer: str | None
    error: bool
    attempt: int

    @property
    def duration(self):
        return self.end - self.start

    def evidence(self):
        return dict(trace_id=self.trace, span_id=self.id, service=self.service, kind=self.kind,
                    duration_ms=round(self.duration / 1e6, 3), http_status=self.status)


def _decode(raw, service, received_ns):
    timing = _span_timing(raw)
    if not timing or not timing["duration_ns"] or timing["end_unix_ns"] > received_ns:
        raise ValueError("invalid-trace")
    attrs = _attributes(raw.get("attributes", []))
    status = attrs.get("http.response.status_code", attrs.get("http.status_code"))
    if status is not None:
        if not re.fullmatch("[1-5][0-9]{2}", str(status)):
            raise ValueError("invalid-trace")
        status = int(status)
    kind = {2: "server", 3: "client", "SPAN_KIND_SERVER": "server",
            "SPAN_KIND_CLIENT": "client"}.get(raw.get("kind"), "internal")
    if kind == "client" and (attrs.get("db.system.name") or attrs.get("db.system")):
        kind = "database"
    parent = raw.get("parentSpanId")
    error = raw.get("status", {}).get("code") in (2, "STATUS_CODE_ERROR") or (status or 0) >= 500
    return Span(_hex_id(raw["traceId"], 32), _hex_id(raw["spanId"], 16),
                _hex_id(parent, 16) if parent and parent != "0"*16 else None,
                service, kind, timing["start_unix_ns"], timing["end_unix_ns"],
                attrs.get("http.request.method", attrs.get("http.method")), attrs.get("http.route"),
                status, attrs.get("peer.service"), error, int(attrs.get("http.request.resend_count", 0)))


def decode_search(body: bytes, received_ns: int, *, allow_core: bool = False):
    """Group by actual trace and span IDs across Jaeger v3 NDJSON frames."""
    traces = defaultdict(dict)
    count = 0
    for line in body.splitlines():
        if not line.strip():
            continue
        frame = json.loads(line)
        if "error" in frame:
            raise ValueError("source-unavailable")
        for resource in frame["result"].get("resourceSpans", []):
            service = _attributes(resource["resource"]["attributes"]).get("service.name")
            if not _is_valid_service(service, allow_core=allow_core):
                raise ValueError("invalid-trace")
            for scope in resource.get("scopeSpans", []):
                for raw in scope.get("spans", []):
                    count += 1
                    if count > MAX_SPANS:
                        raise ValueError("truncated")
                    span = _decode(raw, service, received_ns)
                    if traces[span.trace].setdefault(span.id, span) != span:
                        raise ValueError("conflicting-spans")
    # Jaeger does not expose a next-page token. At the requested depth
    # completeness is unknown even if the result happens to be exact.
    if len(traces) >= MAX_TRACES:
        raise ValueError("truncated")
    return traces


def _union(intervals):
    end = total = 0
    for left, right in sorted(intervals):
        total += max(0, right - max(left, end))
        end = max(end, right)
    return total


def _calls(root, spans):
    """Only attribute synchronous edges with a matching client and server."""
    calls = defaultdict(list)
    for span in spans.values():
        parent = spans.get(span.parent)
        if parent is None and span != root:
            raise ValueError("missing-parent")
        if span.kind == "server" and span != root:
            if parent.kind != "client" or parent.peer not in (None, span.service):
                raise ValueError("invalid-trace")
        if span.kind not in ("client", "database", "server"):
            continue
        node = span
        for _ in range(64):
            if node == root:
                break
            node = spans.get(node.parent)
            if node is None:
                raise ValueError("missing-parent")
        else:
            raise ValueError("invalid-trace")
        if span.kind in ("client", "database"):
            owner = parent
            while owner and owner.kind == "internal":
                owner = spans[owner.parent]
            if not owner or owner.kind != "server" or owner.service != span.service:
                raise ValueError("invalid-trace")
            calls[owner.id].append(span)
    children = {}
    for span in spans.values():
        if span.kind == "server" and span != root:
            if span.parent in children:
                raise ValueError("ambiguous")
            children[span.parent] = span
    return calls, children


def _suspect(server, calls, children, failed, root_share=1.0):
    clients = sorted(calls[server.id], key=lambda x: x.start)
    if not clients:
        if server.status == 504:
            raise ValueError("timeout")
        return server.service
    if failed:
        # A later 200 on the same template can also be an independent operation.
        groups = defaultdict(list)
        for c in clients:
            if c.kind == "database" and c.error:
                raise ValueError("unobserved-peer-boundary")
            if c.status in (408, 429):
                raise ValueError("ambiguous")
            if c.status is None and not c.error and c.duration >= server.duration * 0.8:
                raise ValueError("timeout")
            groups[c.peer, c.method, c.route].append(c)
        suspects = set()
        for key, attempts in groups.items():
            errors = [c for c in attempts if c.error]
            if not errors:
                continue
            if not attempts[-1].error:
                if not (all(key) and all(c.attempt == i for i, c in enumerate(attempts))
                        and all(a.end <= b.start for a, b in zip(attempts, attempts[1:]))
                        and attempts[-1].status is not None and attempts[-1].status < 400):
                    raise ValueError("ambiguous")
                continue
            for c in errors:
                child = children.get(c.id)
                if not child:
                    raise ValueError("unobserved-peer-boundary")
                if not child.error:
                    raise ValueError("ambiguous")
                suspects.add(_suspect(child, calls, children, True))
        if len(suspects) > 1:
            raise ValueError("ambiguous")
        if suspects:
            return suspects.pop()
        if server.status == 504:
            raise ValueError("timeout")
        return server.service

    # Union overlapping waits per service. A short unrelated 5xx must not
    # outweigh the blocking call on a slow, successful request.
    groups = defaultdict(list)
    for c in clients:
        child = children.get(c.id)
        groups[child.service if child else None].append(c)
    def wait(group):
        return _union((max(c.start, server.start), min(c.end, server.end)) for c in group)
    ranked = sorted(groups.values(), key=wait, reverse=True)
    share = wait(ranked[0]) / server.duration
    if wait(clients) < server.duration * 0.5:
        if root_share * (1 - wait(clients) / server.duration) < 0.5:
            raise ValueError("ambiguous")
        return server.service
    if share < 0.6 or (len(ranked) > 1 and share - wait(ranked[1])/server.duration < 0.2):
        raise ValueError("ambiguous")
    if ranked[0][0].id not in children:
        raise ValueError("unobserved-peer-boundary")
    # The share of a nested call cannot grow as we descend. Intersect
    # server work with the caller wait; network gaps have no owner.
    observed = _union((max(server.start, c.start, children[c.id].start),
                       min(server.end, c.end, children[c.id].end)) for c in ranked[0])
    downstream_share = root_share * observed / server.duration
    if downstream_share < 0.5:
        raise ValueError("ambiguous")
    targets = set()
    for c in ranked[0]:
        child = children[c.id]
        if child.duration < c.duration * 0.5:
            raise ValueError("ambiguous")
        targets.add(_suspect(child, calls, children, False, downstream_share))
    if len(targets) != 1:
        raise ValueError("ambiguous")
    return targets.pop()


def rank(traces, incident, start_ns, end_ns):
    votes = Counter()
    edges = {}
    reasons = set()
    evidence = []
    matched = violating = 0
    evidence_truncated = False
    partial = False
    identity = incident["service"], incident["method"], incident["route"]
    for spans in traces.values():
        entries = [s for s in spans.values() if s.kind == "server" and start_ns <= s.start < end_ns
                   and (s.service, s.method, s.route) == identity]
        if not entries:
            continue
        matched += 1
        if len(entries) != 1:
            reasons.add("ambiguous")
            continue
        root = entries[0]
        # A monitored endpoint can itself have an upstream caller. Exclude
        # siblings and ancestors from both the vote and the exported evidence.
        if root.parent:
            if root.parent not in spans:
                # Callers may send a parent that is never exported. Such a trace
                # casts no vote, but it does not invalidate the complete ones.
                partial = True
                continue
            descendants = defaultdict(list)
            for s in spans.values():
                descendants[s.parent].append(s)
            spans = {root.id: root}
            pending = [root]
            while pending:
                for child in descendants[pending.pop().id]:
                    if child.id in spans:
                        raise ValueError("invalid-trace")
                    spans[child.id] = child
                    pending.append(child)
        if root.status is None:
            reasons.add("invalid-trace")
            continue
        failed = root.status >= 500
        if not failed and root.duration <= incident["thresholds"]["p95_ms"] * 1e6:
            continue
        violating += 1
        try:
            calls, children = _calls(root, spans)
            for parent, child in children.items():
                key = spans[parent].service, child.service
                edge = edges.setdefault(key, dict(caller=key[0], callee=key[1], calls=0, errors=0, max_ms=0))
                edge["calls"] += 1
                edge["errors"] += int(child.error)
                edge["max_ms"] = max(edge["max_ms"], round(child.duration / 1e6, 3))
            chain = [s.evidence() for s in spans.values() if s.kind != "internal"]
            if len(evidence) + len(chain) <= 200:
                evidence.extend(chain)
            else:
                evidence_truncated = True
            votes[_suspect(root, calls, children, failed)] += 1
        except ValueError as exc:
            reasons.add(str(exc))
    if partial and violating < 2:
        reasons.add("missing-parent")
    winner, count = votes.most_common(1)[0] if votes else (None, 0)
    second = votes.most_common(2)[1][1] if len(votes) > 1 else 0
    if not reasons:
        if matched and not violating:
            reasons.add("no-violation")
        elif violating < 2:
            reasons.add("insufficient-traces")
        elif count < 0.7 * violating or count - second < 0.25 * violating:
            reasons.add("ambiguous")
    if len(edges) > 200 or (winner and not any(
        e["service"] == winner and e["kind"] == "server" for e in evidence
    )):
        reasons.add("truncated")
        evidence_truncated = True
    return dict(status="no_violation" if reasons == {"no-violation"} else "abstained" if reasons else "ranked",
                qualified_root=None if reasons else winner, trace_count=matched, violating_count=violating,
                votes=count, abstention_reasons=sorted(reasons), edges=list(edges.values())[:200], evidence=evidence,
                evidence_truncated=evidence_truncated)
