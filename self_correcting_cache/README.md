# Self-Correcting Cache Simulator

Discrete-event simulator accompanying the article **Self-Correcting Caches: Refreshing After Failures Without a Stampede**.

Zero external dependencies — runs on the Python 3 standard library.

## Quickstart

```bash
python3 sim.py                 # reproduces the article's default runs (mean of 5 seeds)
python3 sim.py --detailed      # adds event vs. TTL read breakdown and p95/p99 latency
python3 charts.py              # regenerates the SVG charts in charts/
python3 -m unittest test_sim.py
```

## Results at a Glance

### 1. Metadata-store load after a partition split

![Metadata-store load after a partition split](charts/reads_over_time.svg)

> **Why total store reads is 30 (not 10) with 10 cache hosts:** With a 60s TTL over a 150s simulated window, Blocks 1–3 trigger **10 reads from the split** (one per cache host) plus **20 routine background TTL refreshes** (`--detailed` breaks these out as `Event reads` vs. `TTL reads`).

### 2. Fleet convergence: partition split vs. storage node crash

![Router fleet convergence: split vs node crash](charts/convergence_curve.svg)

A hard storage-node crash removes the forwarding record, so routers time out (200 ms) and fall back to suspicion lookups. Peer propagation (Block 4) is what cuts both convergence time (4.1s → 1.2s) and peak metadata-store load (375 → 111 reads/s) in the crash case.

### 3. Scaling fleet size (100 → 5,000 routers, 10 fixed cache hosts)

![Scaling metadata-store load with router fleet size](charts/fleet_scaling.svg)

Under naive refreshes and request collapsing alone, metadata-store load grows with router fleet size. With forwarding records, versioned hints, and hint-aware collapsing, split-triggered store reads stay flat at **O(cache hosts)** (~10 reads even at 5,000 routers).

---

## Mapping Output to the Article

The simulator runs all five strategies across both `split` and `crash` events (mean of 5 seeds: `0..4`):

| Simulator Strategy | Article Table Row | Behavior |
|---|---|---|
| `1. Expiry only` | *(omitted from article table)* | No retry on rejection; waits for 60s TTL expiry (~121k failed requests) |
| `2. Failure as a miss` | `1. Failure as a miss` | Every rejection forces an uncollapsed metadata-store read |
| `3. Miss plus collapsing` | `2. Miss plus collapsing` | Collapses concurrent in-flight reads per router and cache host |
| `4. Forwarding record, hints, collapsing` | `3. Record, hints, collapsing` | Blocks 1–3: forwarding record + `failed_version` hint + hint-aware collapsing |
| `5. Strategy 4 plus peer propagation` | `4. Blocks 1–3 + peers` | All four blocks: adds lightweight router-to-router gossip |

## CLI Options

Explore sensitivity to fleet size, traffic rate, TTL, gossip fanout, or network latency jitter without editing code:

```bash
# Scale up to 5,000 routers
python3 sim.py --routers 5000 --event split --detailed

# Tune peer gossip (fanout=3, 2 rounds) on a node crash
python3 sim.py --event crash --fanout 3 --rounds 2 --detailed

# Add +/- 20% uniform network latency jitter
python3 sim.py --jitter 0.2 --detailed

# Export machine-readable results
python3 sim.py --format json
python3 sim.py --format csv > results.csv
```

Run `python3 sim.py --help` for the full flag list.

## Modeling Assumptions

- **Traffic:** Poisson arrivals at `rate` req/s per router for the affected key range (`1,000 × 2.0 = 2,000 req/s` total by default).
- **Initial cache expiry:** Router and cache-host TTLs are uniformly staggered across `[0, TTL)` at `t = 0`.
- **Latencies (defaults):** storage hop `1 ms`, cache-service lookup `2 ms`, metadata-store read `10 ms`, crashed-node timeout `200 ms`, gossip hop `50 ms` (deterministic by default for reproducibility; pass `--jitter` to add variance).
- **Gossip:** Each newly informed router sends `fanout` (default `2`) messages per round for `rounds` (default `3`) rounds.

## Files

- `sim.py` — discrete-event simulator (`SimConfig`, `Strategy`, `FailureEvent`, `accept()`, `run()`, CLI)
- `charts.py` — stdlib-only SVG chart generator driven directly by `sim.py`
- `test_sim.py` — stdlib unit and invariant tests (including exact article-number regression checks)
- `charts/` — pre-generated SVG charts referenced above
