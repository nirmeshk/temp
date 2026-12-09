"""Self-correcting cache simulator. Standard library only.

Models the reference architecture: routers with a local cache, a cache service
made of several hosts, a metadata store (source of truth), and storage nodes.
At time 0 one partition changes (a split, or a crash of its node) and the
metadata store moves from version 7 to version 8. Five strategies are compared.

    python3 sim.py            # prints a results table (mean of 5 seeds)
"""
import heapq
import itertools
import random
import statistics

ROUTERS, CACHE_HOSTS = 1000, 10
RATE = 2.0                 # requests per second, per router, for the affected keys
TTL = 60.0                 # cache lifetime on routers and on cache hosts, seconds
HOP, LOOKUP, READ = 0.001, 0.002, 0.010   # storage hop, cache-service call, metadata store read
TIMEOUT = 0.200            # how long a request to a crashed node takes to fail
GOSSIP_DELAY, FANOUT, ROUNDS = 0.050, 2, 3
HORIZON = 150.0
OLD, NEW = 7, 8

STRATEGIES = {
    1: "Expiry only",
    2: "Failure as a miss",
    3: "Miss plus collapsing",
    4: "Forwarding record, hints, collapsing",
    5: "Strategy 4 plus peer propagation",
}


def accept(cached_version, failed_version):
    """The version rule: a cached answer is usable only if it is newer than the one that failed."""
    return cached_version > failed_version


def run(strategy, event, seed):
    rng = random.Random(seed)
    seq = itertools.count()
    q = []
    router_ver = [OLD] * ROUTERS
    router_exp = [rng.uniform(0, TTL) for _ in range(ROUTERS)]
    router_busy = [False] * ROUTERS          # a refresh is already in flight for this router
    gossiped = [False] * ROUTERS
    host_ver = [OLD] * CACHE_HOSTS
    host_exp = [rng.uniform(0, TTL) for _ in range(CACHE_HOSTS)]
    host_waiters = [None] * CACHE_HOSTS      # routers sharing the read in flight on this host
    m = dict(failed=0, delayed=0, reads=0, peer_msgs=0, converged=None, wasted_hops=0, lookups=0)
    delays = []                              # added delay of each request that hit the old owner and later succeeded
    waiting = [[] for _ in range(ROUTERS)]   # arrival times of requests waiting for this router's refresh
    reads_per_second = {}
    stale = ROUTERS

    def at(t, kind, *args):
        heapq.heappush(q, (t, next(seq), kind, args))

    def store_read(t):
        m["reads"] += 1
        reads_per_second[int(t)] = reads_per_second.get(int(t), 0) + 1

    def learn(t, r, version):
        nonlocal stale
        if version > router_ver[r]:
            router_ver[r] = version
            stale -= 1
            if stale == 0:
                m["converged"] = t
        router_exp[r] = t + TTL

    def collapsed_read(t, h, r):
        """Identical lookups on one host share a single read of the metadata store."""
        if host_waiters[h] is None:
            host_waiters[h] = [r]
            store_read(t)
            at(t + READ, "read_done", h)
        else:
            host_waiters[h].append(r)

    def start_gossip(t, r):
        if strategy == 5 and not gossiped[r]:
            gossiped[r] = True
            at(t + GOSSIP_DELAY, "gossip", r, 1)

    for r in range(ROUTERS):
        at(rng.expovariate(RATE), "request", r)

    while q:
        t, _, kind, args = heapq.heappop(q)
        if kind == "request":
            (r,) = args
            if t < HORIZON:
                at(t + rng.expovariate(RATE), "request", r)
            if t >= router_exp[r]:                       # ordinary expiry: plain lookup
                h = rng.randrange(CACHE_HOSTS)
                if t >= host_exp[h]:
                    store_read(t)
                    host_ver[h], host_exp[h] = NEW, t + TTL
                learn(t, r, host_ver[h])
            if router_ver[r] == OLD:                     # the request goes to the old owner
                at(t + (HOP if event == "split" else TIMEOUT), "rejected", r, t)

        elif kind == "rejected":
            r, t0 = args                                 # t0 is when the request arrived
            h = rng.randrange(CACHE_HOSTS)
            m["wasted_hops"] += 1                        # a call to the old owner that served nothing
            if strategy == 1:
                m["failed"] += 1                         # nothing corrects the router; a retry fails too
            elif router_ver[r] == NEW:                   # corrected while this request was in flight
                delays.append(t + HOP - t0)
            elif strategy == 2:                          # every failure forces its own read
                at(t + LOOKUP, "forced", h, r, t0)
            elif strategy == 3 or event == "crash":      # forced or suspicion lookup, collapsed
                waiting[r].append(t0)
                if not router_busy[r]:
                    router_busy[r] = True
                    at(t + LOOKUP, "bypass", h, r)
            else:                                        # split, strategies 4 and 5
                learn(t, r, NEW)                         # the reply carried the forwarding record
                delays.append(t + HOP - t0)
                at(t + LOOKUP, "hinted", h, r, OLD)
                start_gossip(t, r)

        elif kind == "forced":
            h, r, t0 = args
            m["lookups"] += 1
            store_read(t)
            at(t + READ, "forced_done", h, r, t0)
        elif kind == "forced_done":
            h, r, t0 = args
            host_ver[h], host_exp[h] = NEW, t + TTL
            waiting[r].append(t0)
            at(t + LOOKUP, "refreshed", r)
        elif kind == "bypass":
            h, r = args
            m["lookups"] += 1
            collapsed_read(t, h, r)
        elif kind == "hinted":
            h, r, failed_version = args
            m["lookups"] += 1
            if not accept(host_ver[h], failed_version):  # this tier is stale: read one tier lower
                collapsed_read(t, h, r)
        elif kind == "read_done":
            (h,) = args
            host_ver[h], host_exp[h] = NEW, t + TTL
            for r in host_waiters[h]:
                at(t + LOOKUP, "refreshed", r)
            host_waiters[h] = None
        elif kind == "refreshed":
            (r,) = args
            router_busy[r] = False
            learn(t, r, NEW)
            delays.extend(t + HOP - t0 for t0 in waiting[r])   # the waiting requests are retried now
            waiting[r].clear()
            start_gossip(t, r)
        elif kind == "gossip":
            r, round_no = args
            for p in rng.sample(range(ROUTERS), FANOUT):
                m["peer_msgs"] += 1
                if router_ver[p] == OLD:                 # apply only if newer, then pass it on
                    learn(t, p, NEW)
                    start_gossip(t, p)
            if round_no < ROUNDS:
                at(t + GOSSIP_DELAY, "gossip", r, round_no + 1)

    m["peak_reads_per_s"] = max(reads_per_second.values())
    m["delayed"] = len(delays)
    m["median_delay_ms"] = 1000 * statistics.median(delays) if delays else 0
    m["extra_rpcs"] = m["wasted_hops"] + m["lookups"] + m["reads"] + m["peer_msgs"]
    return m


def main():
    keys = ["failed", "delayed", "median_delay_ms", "peak_reads_per_s", "reads", "converged", "wasted_hops", "lookups", "peer_msgs", "extra_rpcs"]
    print(f"{ROUTERS} routers, {CACHE_HOSTS} cache hosts, {RATE * ROUTERS:.0f} requests/s for the affected keys, "
          f"{TTL:.0f} s cache lifetime, {HORIZON:.0f} s simulated, mean of 5 seeds\n")
    for event in ("split", "crash"):
        print(f"Event: {event}")
        print("| Strategy | Requests that failed | Requests delayed | Median added delay (ms) | Peak store reads per second "
              "| Store reads | Seconds until every router is correct | Calls to the old owner | Cache service lookups | Peer messages | Extra calls in total |")
        print("|---|---|---|---|---|---|---|---|---|---|---|")
        for s, name in STRATEGIES.items():
            runs = [run(s, event, seed) for seed in range(5)]
            row = []
            for k in keys:
                v = statistics.mean(x[k] for x in runs)
                row.append(f"{v:,.1f}" if k == "converged" else f"{v:,.0f}")
            print(f"| {s}. {name} | " + " | ".join(row) + " |")
        print()


if __name__ == "__main__":
    main()
