"""Fast stdlib unit and invariant tests for sim.py."""

from __future__ import annotations

import statistics
import unittest

from sim import FailureEvent, NEW_VERSION, OLD_VERSION, SimConfig, Strategy, accept, run


class TestSelfCorrectingCacheSim(unittest.TestCase):
    def test_accept_version_rule(self) -> None:
        self.assertFalse(accept(OLD_VERSION, OLD_VERSION))
        self.assertFalse(accept(OLD_VERSION - 1, OLD_VERSION))
        self.assertTrue(accept(NEW_VERSION, OLD_VERSION))

    def test_deterministic_reproducibility(self) -> None:
        cfg = SimConfig(routers=100, cache_hosts=5, horizon=20.0)
        a = run(Strategy.BLOCKS_1_TO_3, FailureEvent.SPLIT, seed=42, config=cfg)
        b = run(Strategy.BLOCKS_1_TO_3, FailureEvent.SPLIT, seed=42, config=cfg)
        self.assertEqual(a, b)

    def test_blocks_1_to_3_bounds_split_reads_to_cache_hosts(self) -> None:
        cfg = SimConfig(routers=400, cache_hosts=8, horizon=30.0)
        res = run(Strategy.BLOCKS_1_TO_3, FailureEvent.SPLIT, seed=0, config=cfg)
        self.assertEqual(res["failed"], 0)
        self.assertLessEqual(res["event_reads"], cfg.cache_hosts)
        self.assertEqual(res["reads"], res["event_reads"] + res["ttl_reads"])

    def test_blocks_1_to_3_beats_collapsing_on_split(self) -> None:
        cfg = SimConfig(routers=500, cache_hosts=10, horizon=30.0)
        collapsing = run(Strategy.MISS_PLUS_COLLAPSING, FailureEvent.SPLIT, seed=1, config=cfg)
        self_correcting = run(Strategy.BLOCKS_1_TO_3, FailureEvent.SPLIT, seed=1, config=cfg)
        self.assertLess(self_correcting["event_reads"], collapsing["event_reads"] * 0.1)
        self.assertLess(self_correcting["median_delay_ms"], collapsing["median_delay_ms"])

    def test_peer_propagation_helps_on_node_crash(self) -> None:
        cfg = SimConfig(routers=500, cache_hosts=10, horizon=30.0)
        no_gossip = run(Strategy.BLOCKS_1_TO_3, FailureEvent.CRASH, seed=2, config=cfg)
        with_gossip = run(Strategy.ALL_FOUR_BLOCKS, FailureEvent.CRASH, seed=2, config=cfg)
        self.assertLess(with_gossip["delayed"], no_gossip["delayed"])
        self.assertLess(with_gossip["peak_reads_per_s"], no_gossip["peak_reads_per_s"])
        self.assertLess(with_gossip["converged"], no_gossip["converged"])

    def test_article_default_split_numbers(self) -> None:
        """Guards exact reproduction of the headline split metrics in the article."""
        cfg = SimConfig()
        naive = [run(Strategy.FAILURE_AS_MISS, FailureEvent.SPLIT, s, cfg) for s in range(5)]
        blocks = [run(Strategy.BLOCKS_1_TO_3, FailureEvent.SPLIT, s, cfg) for s in range(5)]
        peers = [run(Strategy.ALL_FOUR_BLOCKS, FailureEvent.SPLIT, s, cfg) for s in range(5)]

        self.assertEqual(round(statistics.mean(r["reads"] for r in naive)), 1041)
        self.assertEqual(round(statistics.mean(r["peak_reads_per_s"] for r in naive)), 887)
        self.assertEqual(round(statistics.mean(r["reads"] for r in blocks)), 30)
        self.assertEqual(round(statistics.mean(r["event_reads"] for r in blocks)), 10)
        self.assertEqual(round(statistics.mean(r["peak_reads_per_s"] for r in blocks)), 10)
        self.assertAlmostEqual(statistics.mean(r["converged"] for r in peers), 0.5, places=1)

    def test_jitter_option_runs_cleanly(self) -> None:
        cfg = SimConfig(routers=100, cache_hosts=5, horizon=15.0, jitter=0.2)
        res = run(Strategy.BLOCKS_1_TO_3, FailureEvent.SPLIT, seed=0, config=cfg)
        self.assertEqual(res["failed"], 0)
        self.assertGreaterEqual(res["p99_delay_ms"], res["median_delay_ms"])


if __name__ == "__main__":
    unittest.main()
