"""Self-correcting cache simulator (Python standard library only).

Models the four-part reference architecture from "Self-Correcting Caches:
Refreshing After Failures Without a Stampede":
  - Routers with an in-memory local routing cache
  - A shared cache service spread across multiple cache hosts
  - A durable metadata store (source of truth)
  - Storage nodes holding partitions

At t = 0 a single hot partition changes (either a live split or a hard node
crash) and the metadata store moves from version 7 to version 8. Five refresh
strategies are compared (Strategies 2-5 correspond to rows 1-4 in the article's
Experiment table; Strategy 1 is the no-retry TTL-expiry baseline).

Usage:
    python3 sim.py                        # reproduces article defaults (5 seeds)
    python3 sim.py --detailed             # adds event/TTL read split + p95/p99 delay
    python3 sim.py --routers 5000         # custom fleet size
    python3 sim.py --event split --format json
"""

from __future__ import annotations

import argparse
import csv
import heapq
import io
import itertools
import json
import random
import statistics
from dataclasses import asdict, dataclass
from enum import Enum, IntEnum
from typing import Any


class Strategy(IntEnum):
    """Refresh strategies evaluated by the simulator."""

    EXPIRY_ONLY = 1                  # Baseline: wait for TTL expiry; no retries
    FAILURE_AS_MISS = 2              # Every rejection forces an uncollapsed store read
    MISS_PLUS_COLLAPSING = 3         # Collapses concurrent reads per router and cache host
    BLOCKS_1_TO_3 = 4                # Forwarding record + versioned hints + collapsing
    ALL_FOUR_BLOCKS = 5              # Blocks 1-3 + peer propagation (gossip)


STRATEGY_LABELS: dict[Strategy, str] = {
    Strategy.EXPIRY_ONLY: "Expiry only",
    Strategy.FAILURE_AS_MISS: "Failure as a miss",
    Strategy.MISS_PLUS_COLLAPSING: "Miss plus collapsing",
    Strategy.BLOCKS_1_TO_3: "Forwarding record, hints, collapsing",
    Strategy.ALL_FOUR_BLOCKS: "Strategy 4 plus peer propagation",
}


class FailureEvent(str, Enum):
    """Topology change occurring at t = 0."""

    SPLIT = "split"   # Live partition split: old owner is alive and can return a forwarding record
    CRASH = "crash"   # Storage node crash: old owner is unreachable; routers hit timeouts


OLD_VERSION = 7
NEW_VERSION = 8


@dataclass(frozen=True)
class SimConfig:
    """Simulation parameters. Defaults match the article's Experiment section."""

    routers: int = 1000
    cache_hosts: int = 10
    rate: float = 2.0            # Requests/sec per router for the moved key range
    ttl: float = 60.0            # Cache lifetime on routers and cache hosts (seconds)
    hop: float = 0.001           # Single storage-node RPC latency (seconds)
    lookup: float = 0.002        # Router -> cache-service RPC latency (seconds)
    read: float = 0.010          # Cache-service -> metadata-store read latency (seconds)
    timeout: float = 0.200       # Timeout when contacting a crashed storage node (seconds)
    gossip_delay: float = 0.050  # Delay between peer gossip rounds (seconds)
    fanout: int = 2              # Peers notified per gossip round
    rounds: int = 3              # Number of gossip rounds per informed router
    horizon: float = 150.0       # Total simulated duration (seconds)
    jitter: float = 0.0          # Optional +/- fractional latency jitter (0.0 = deterministic)


def accept(cached_version: int, failed_version: int) -> bool:
    """Block 3 version rule: accept a cached answer only if newer than what failed."""
    return cached_version > failed_version


def _percentile(sorted_vals: list[float], pct: float) -> float:
    """Nearest-rank percentile over a pre-sorted non-empty list."""
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, int(round((pct / 100.0) * (len(sorted_vals) - 1)))))
    return sorted_vals[idx]


def run(
    strategy: int | Strategy,
    event: str | FailureEvent,
    seed: int,
    config: SimConfig | None = None,
    *,
    record_traces: bool = False,
    bucket_sec: float = 0.1,
    trace_window_sec: float = 6.0,
) -> dict[str, Any]:
    """Run one discrete-event simulation for a given strategy, event, and RNG seed.

    Note on reproducibility: when config uses default jitter=0.0, the exact RNG
    call order is preserved so default metrics match the published article table.
    """
    cfg = config or SimConfig()
    strat = Strategy(strategy)
    ev = FailureEvent(event)

    rng = random.Random(seed)
    seq = itertools.count()
    queue: list[tuple[float, int, str, tuple[Any, ...]]] = []

    # Router state (Tier 1: local in-memory routing cache)
    router_ver = [OLD_VERSION] * cfg.routers
    router_exp = [rng.uniform(0, cfg.ttl) for _ in range(cfg.routers)]
    router_busy = [False] * cfg.routers      # True while this router has a refresh in flight
    gossiped = [False] * cfg.routers

    # Cache-service state (Tier 2: shared cache hosts)
    host_ver = [OLD_VERSION] * cfg.cache_hosts
    host_exp = [rng.uniform(0, cfg.ttl) for _ in range(cfg.cache_hosts)]
    host_waiters: list[list[int] | None] = [None] * cfg.cache_hosts

    # Metrics
    metrics: dict[str, Any] = dict(
        failed=0,
        delayed=0,
        reads=0,
        event_reads=0,
        ttl_reads=0,
        peer_msgs=0,
        converged=None,
        wasted_hops=0,
        lookups=0,
    )
    delays: list[float] = []
    waiting: list[list[float]] = [[] for _ in range(cfg.routers)]
    reads_per_second: dict[int, int] = {}
    reads_per_bucket: dict[int, int] = {}
    convergence_trace: list[tuple[float, float]] = [(0.0, 0.0)] if record_traces else []
    stale = cfg.routers

    def lat(base: float) -> float:
        if cfg.jitter <= 0.0:
            return base
        return base * rng.uniform(1.0 - cfg.jitter, 1.0 + cfg.jitter)

    def schedule(t: float, kind: str, *args: Any) -> None:
        heapq.heappush(queue, (t, next(seq), kind, args))

    def record_store_read(t: float, *, from_ttl: bool = False) -> None:
        metrics["reads"] += 1
        if from_ttl:
            metrics["ttl_reads"] += 1
        else:
            metrics["event_reads"] += 1
        sec = int(t)
        reads_per_second[sec] = reads_per_second.get(sec, 0) + 1
        if record_traces and t <= trace_window_sec:
            b = int(t / bucket_sec)
            reads_per_bucket[b] = reads_per_bucket.get(b, 0) + 1

    def learn(t: float, r: int, version: int) -> None:
        nonlocal stale
        if version > router_ver[r]:
            router_ver[r] = version
            stale -= 1
            if record_traces:
                convergence_trace.append((t, (cfg.routers - stale) / cfg.routers))
            if stale == 0:
                metrics["converged"] = t
        router_exp[r] = t + cfg.ttl

    def collapsed_read(t: float, h: int, r: int) -> None:
        """Block 3: collapse identical in-flight lookups on cache host h into one store read."""
        if host_waiters[h] is None:
            host_waiters[h] = [r]
            record_store_read(t, from_ttl=False)
            schedule(t + lat(cfg.read), "read_done", h)
        else:
            host_waiters[h].append(r)

    def start_gossip(t: float, r: int) -> None:
        """Block 4: propagate newly learned metadata to random peers."""
        if strat is Strategy.ALL_FOUR_BLOCKS and not gossiped[r]:
            gossiped[r] = True
            schedule(t + lat(cfg.gossip_delay), "gossip", r, 1)

    # Seed initial request arrivals across the router fleet
    for r in range(cfg.routers):
        schedule(rng.expovariate(cfg.rate), "request", r)

    while queue:
        t, _, kind, args = heapq.heappop(queue)

        if kind == "request":
            (r,) = args
            if t < cfg.horizon:
                schedule(t + rng.expovariate(cfg.rate), "request", r)

            # Ordinary TTL expiry: standard cache lookup
            if t >= router_exp[r]:
                h = rng.randrange(cfg.cache_hosts)
                if t >= host_exp[h]:
                    record_store_read(t, from_ttl=True)
                    host_ver[h], host_exp[h] = NEW_VERSION, t + cfg.ttl
                learn(t, r, host_ver[h])

            # Stale router routes to the old owner, which rejects (split) or times out (crash)
            if router_ver[r] == OLD_VERSION:
                fail_delay = lat(cfg.hop) if ev is FailureEvent.SPLIT else lat(cfg.timeout)
                schedule(t + fail_delay, "rejected", r, t)

        elif kind == "rejected":
            r, t0 = args
            h = rng.randrange(cfg.cache_hosts)
            metrics["wasted_hops"] += 1

            if strat is Strategy.EXPIRY_ONLY:
                metrics["failed"] += 1
            elif router_ver[r] == NEW_VERSION:
                # Corrected by an earlier request or gossip while this request was in flight
                delays.append(t + lat(cfg.hop) - t0)
            elif strat is Strategy.FAILURE_AS_MISS:
                # Naive refresh: every failure forces its own metadata-store read
                schedule(t + lat(cfg.lookup), "forced", h, r, t0)
            elif strat is Strategy.MISS_PLUS_COLLAPSING or ev is FailureEvent.CRASH:
                # Refresh flag (Strategy 3) or suspicion timeout (crash): bypass cache, collapse in flight
                waiting[r].append(t0)
                if not router_busy[r]:
                    router_busy[r] = True
                    schedule(t + lat(cfg.lookup), "bypass", h, r)
            else:
                # Block 1 (split, Strategies 4 & 5): old owner returns the forwarding record
                learn(t, r, NEW_VERSION)
                delays.append(t + lat(cfg.hop) - t0)
                # Block 2: send versioned failure hint asynchronously to repair the cache tier
                schedule(t + lat(cfg.lookup), "hinted", h, r, OLD_VERSION)
                start_gossip(t, r)

        elif kind == "forced":
            h, r, t0 = args
            metrics["lookups"] += 1
            record_store_read(t, from_ttl=False)
            schedule(t + lat(cfg.read), "forced_done", h, r, t0)

        elif kind == "forced_done":
            h, r, t0 = args
            host_ver[h], host_exp[h] = NEW_VERSION, t + cfg.ttl
            waiting[r].append(t0)
            schedule(t + lat(cfg.lookup), "refreshed", r)

        elif kind == "bypass":
            h, r = args
            metrics["lookups"] += 1
            collapsed_read(t, h, r)

        elif kind == "hinted":
            h, r, failed_version = args
            metrics["lookups"] += 1
            # Block 3: only read the metadata store if this cache host is still stale
            if not accept(host_ver[h], failed_version):
                collapsed_read(t, h, r)

        elif kind == "read_done":
            (h,) = args
            host_ver[h], host_exp[h] = NEW_VERSION, t + cfg.ttl
            for waiter in host_waiters[h] or ():
                schedule(t + lat(cfg.lookup), "refreshed", waiter)
            host_waiters[h] = None

        elif kind == "refreshed":
            (r,) = args
            router_busy[r] = False
            learn(t, r, NEW_VERSION)
            retry_hop = lat(cfg.hop)
            delays.extend(t + retry_hop - t0 for t0 in waiting[r])
            waiting[r].clear()
            start_gossip(t, r)

        elif kind == "gossip":
            r, round_no = args
            for peer in rng.sample(range(cfg.routers), cfg.fanout):
                metrics["peer_msgs"] += 1
                if router_ver[peer] == OLD_VERSION:
                    learn(t, peer, NEW_VERSION)
                    start_gossip(t, peer)
            if round_no < cfg.rounds:
                schedule(t + lat(cfg.gossip_delay), "gossip", r, round_no + 1)

    sorted_delays = sorted(delays)
    metrics["peak_reads_per_s"] = max(reads_per_second.values(), default=0)
    metrics["delayed"] = len(delays)
    metrics["median_delay_ms"] = 1000.0 * statistics.median(sorted_delays) if sorted_delays else 0.0
    metrics["p95_delay_ms"] = 1000.0 * _percentile(sorted_delays, 95.0)
    metrics["p99_delay_ms"] = 1000.0 * _percentile(sorted_delays, 99.0)
    metrics["extra_rpcs"] = (
        metrics["wasted_hops"] + metrics["lookups"] + metrics["reads"] + metrics["peer_msgs"]
    )
    if metrics["converged"] is None:
        metrics["converged"] = cfg.horizon

    if record_traces:
        metrics["reads_per_second"] = reads_per_second
        metrics["reads_per_bucket"] = reads_per_bucket
        metrics["bucket_sec"] = bucket_sec
        metrics["convergence_trace"] = convergence_trace

    return metrics


def summarize(
    events: list[FailureEvent],
    seeds: int,
    config: SimConfig,
    strategies: list[Strategy] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Run all requested strategies across seeds and aggregate mean metrics."""
    strats = strategies or list(Strategy)
    metric_keys = [
        "failed",
        "delayed",
        "median_delay_ms",
        "p95_delay_ms",
        "p99_delay_ms",
        "peak_reads_per_s",
        "reads",
        "event_reads",
        "ttl_reads",
        "converged",
        "wasted_hops",
        "lookups",
        "peer_msgs",
        "extra_rpcs",
    ]
    results: dict[str, list[dict[str, Any]]] = {}
    for ev in events:
        rows: list[dict[str, Any]] = []
        for s in strats:
            runs = [run(s, ev, seed, config) for seed in range(seeds)]
            row: dict[str, Any] = {
                "strategy_id": int(s),
                "strategy": STRATEGY_LABELS[s],
            }
            for k in metric_keys:
                row[k] = statistics.mean(r[k] for r in runs)
            rows.append(row)
        results[ev.value] = rows
    return results


def _format_markdown(
    results: dict[str, list[dict[str, Any]]],
    config: SimConfig,
    seeds: int,
    detailed: bool,
) -> str:
    lines = [
        f"{config.routers} routers, {config.cache_hosts} cache hosts, "
        f"{config.rate * config.routers:.0f} requests/s for the affected keys, "
        f"{config.ttl:.0f} s cache lifetime, {config.horizon:.0f} s simulated, "
        f"mean of {seeds} seeds",
        "",
    ]

    if detailed:
        cols = [
            ("failed", "Requests failed", "{:,.0f}"),
            ("delayed", "Requests delayed", "{:,.0f}"),
            ("median_delay_ms", "p50 delay (ms)", "{:,.0f}"),
            ("p95_delay_ms", "p95 delay (ms)", "{:,.0f}"),
            ("p99_delay_ms", "p99 delay (ms)", "{:,.0f}"),
            ("peak_reads_per_s", "Peak store reads/s", "{:,.0f}"),
            ("reads", "Store reads", "{:,.0f}"),
            ("event_reads", "Event reads", "{:,.0f}"),
            ("ttl_reads", "TTL reads", "{:,.0f}"),
            ("converged", "Converged (s)", "{:,.1f}"),
            ("extra_rpcs", "Extra calls total", "{:,.0f}"),
        ]
    else:
        cols = [
            ("failed", "Requests that failed", "{:,.0f}"),
            ("delayed", "Requests delayed", "{:,.0f}"),
            ("median_delay_ms", "Median added delay (ms)", "{:,.0f}"),
            ("peak_reads_per_s", "Peak store reads per second", "{:,.0f}"),
            ("reads", "Store reads", "{:,.0f}"),
            ("converged", "Seconds until every router is correct", "{:,.1f}"),
            ("wasted_hops", "Calls to the old owner", "{:,.0f}"),
            ("lookups", "Cache service lookups", "{:,.0f}"),
            ("peer_msgs", "Peer messages", "{:,.0f}"),
            ("extra_rpcs", "Extra calls in total", "{:,.0f}"),
        ]

    for ev_name, rows in results.items():
        lines.append(f"Event: {ev_name}")
        header = "| Strategy | " + " | ".join(label for _, label, _ in cols) + " |"
        sep = "|---|" + "|".join("---" for _ in cols) + "|"
        lines.append(header)
        lines.append(sep)
        for row in rows:
            vals = [fmt.format(row[k]) for k, _, fmt in cols]
            lines.append(f"| {row['strategy_id']}. {row['strategy']} | " + " | ".join(vals) + " |")
        lines.append("")
    return "\n".join(lines)


def _format_csv(results: dict[str, list[dict[str, Any]]]) -> str:
    buf = io.StringIO()
    first_rows = next(iter(results.values()), [])
    if not first_rows:
        return ""
    fieldnames = ["event"] + list(first_rows[0].keys())
    writer = csv.DictWriter(buf, fieldnames=fieldnames)
    writer.writeheader()
    for ev_name, rows in results.items():
        for row in rows:
            writer.writerow({"event": ev_name, **row})
    return buf.getvalue()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Simulate routing-cache refresh strategies after a partition split or node crash."
    )
    parser.add_argument("--routers", type=int, default=SimConfig.routers, help="Number of routers (default: 1000)")
    parser.add_argument("--cache-hosts", type=int, default=SimConfig.cache_hosts, help="Number of shared cache hosts (default: 10)")
    parser.add_argument("--rate", type=float, default=SimConfig.rate, help="Requests/sec per router for moved keys (default: 2.0)")
    parser.add_argument("--ttl", type=float, default=SimConfig.ttl, help="Cache TTL in seconds (default: 60.0)")
    parser.add_argument("--horizon", type=float, default=SimConfig.horizon, help="Simulated duration in seconds (default: 150.0)")
    parser.add_argument("--fanout", type=int, default=SimConfig.fanout, help="Peer gossip fanout per round (default: 2)")
    parser.add_argument("--rounds", type=int, default=SimConfig.rounds, help="Peer gossip rounds per router (default: 3)")
    parser.add_argument("--gossip-delay", type=float, default=SimConfig.gossip_delay, help="Seconds between gossip rounds (default: 0.05)")
    parser.add_argument("--jitter", type=float, default=0.0, help="Optional +/- fractional latency jitter, e.g. 0.2 (default: 0.0)")
    parser.add_argument("--seeds", type=int, default=5, help="Number of random seeds to average (default: 5)")
    parser.add_argument("--event", choices=("all", "split", "crash"), default="all", help="Failure event to simulate (default: all)")
    parser.add_argument("--format", choices=("markdown", "json", "csv"), default="markdown", help="Output format (default: markdown)")
    parser.add_argument("--detailed", action="store_true", help="Show event/TTL read breakdown and p95/p99 latency in markdown output")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    cfg = SimConfig(
        routers=args.routers,
        cache_hosts=args.cache_hosts,
        rate=args.rate,
        ttl=args.ttl,
        horizon=args.horizon,
        fanout=args.fanout,
        rounds=args.rounds,
        gossip_delay=args.gossip_delay,
        jitter=args.jitter,
    )
    events = [FailureEvent.SPLIT, FailureEvent.CRASH] if args.event == "all" else [FailureEvent(args.event)]
    results = summarize(events, args.seeds, cfg)

    if args.format == "json":
        print(json.dumps({"config": asdict(cfg), "seeds": args.seeds, "results": results}, indent=2))
    elif args.format == "csv":
        print(_format_csv(results), end="")
    else:
        print(_format_markdown(results, cfg, args.seeds, args.detailed), end="")


if __name__ == "__main__":
    main()
