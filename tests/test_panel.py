"""Offline tests using a disposable Codex home and synthetic rollouts."""
import json
import os
import sqlite3
import sys
import time
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
with patch.dict(os.environ, {"LOCALAPPDATA": os.devnull, "CODEX_HOME": os.devnull}):
    import live
    import official_rates
    import usage


def event(stamp, count, used, reset):
    return json.dumps({
        "timestamp": datetime.fromtimestamp(stamp, timezone.utc).isoformat(),
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {"total_token_usage": {"input_tokens": count}},
            "rate_limits": {"primary": {
                "used_percent": used, "resets_at": reset, "window_minutes": 300
            }},
        },
    }) + "\n"


class RolloutTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.logs = home / "sessions"
        self.logs.mkdir()
        self.enterContext(patch.object(live, "_home", home))
        self.enterContext(patch.multiple(usage, root=home, dirs=[self.logs],
                                         CACHE_DIR=home / "cache", cache={}, coverage={}))
        self.addCleanup(live._cache.clear)
        self.addCleanup(live._quota_snapshot.cache_clear)
        self.now = int(time.time())
        self.db = self.enterContext(closing(sqlite3.connect(home / "state_1.sqlite")))
        self.db.executescript("""
            CREATE TABLE threads (id, title, name, model, rollout_path, tokens_used,
                source, project_id, archived, thread_source, updated_at);
            CREATE TABLE projects (id, name, position);
            CREATE TABLE thread_spawn_edges (child_thread_id, parent_thread_id);
        """)

    def add_thread(self, tid, content, updated):
        path = self.logs / f"{tid}.jsonl"
        path.write_text(content, encoding="utf-8")
        self.db.execute("""
            INSERT INTO threads VALUES
            (?, ?, '', 'demo', ?, 1, 'cli', NULL, 0, 'user', ?)
        """, (tid, tid, str(path), updated))
        self.db.commit()
        return path

    def test_old_selection_uses_latest_quota_event(self):
        now = self.now
        self.add_thread("new", event(now - 10, 10, 30, now + 60)
                        + event(now - 5, 10, 35, now + 60), now - 5)
        self.add_thread("old", event(now - 500, 7, 80, now + 60), now)
        result = live.live("old")
        self.assertEqual(result["turn"][0], 7)
        self.assertEqual(result["rateLimitsAt"], now - 5)
        self.assertEqual(result["rateLimits"][0]["used"], 35)

    def test_expired_quota_does_not_restore_older_window(self):
        now = self.now
        self.add_thread("old", event(now - 500, 7, 80, now + 60), now)
        self.add_thread("new", event(now - 10, 10, 30, now - 1), now)
        self.assertEqual(live.live("old")["rateLimits"], [])

    def test_agent_rolls_up_even_if_parent_is_outside_range(self):
        self.db.executescript("""
            INSERT INTO thread_spawn_edges VALUES ('child', 'parent'), ('leaf', 'child');
        """)
        self.add_thread("parent", "", 0)
        self.add_thread("child", "", 0)
        self.add_thread("leaf", event(self.now, 12, 5, self.now + 60), self.now)
        data = usage.snapshot()
        self.assertEqual(data["conversationIds"], {"leaf": "parent"})
        self.assertEqual(data["otherTitles"]["parent"], "parent")
        self.assertEqual(data["rows"][0][1], "leaf")  # Keep per-agent live metrics.

    def test_repeated_totals_and_incremental_read(self):
        row = event(self.now, 10, 15, self.now + 60)
        path = self.add_thread("sample", row + row, self.now)
        self.assertEqual(len(usage.snapshot()["rows"]), 1)
        with path.open("a", encoding="utf-8") as log:
            log.write(event(self.now + 1, 17, 20, self.now + 60))
        self.assertEqual([r[3] for r in usage.snapshot()["rows"]], [10, 7])


class PriceTests(unittest.TestCase):
    sheet = """Prices per 1M tokens
### Standard pricing data
| Model | Output | Input | Cached input |
| demo | $8 | $2 | $0.25 |
"""

    def test_prices_follow_column_names(self):
        self.assertEqual(official_rates.parse(self.sheet, ["demo"]), {"demo": [2, .25, 8]})

    def test_conflicting_prices_are_rejected(self):
        with self.assertRaises(ValueError):
            official_rates.parse(self.sheet + "| demo | $9 | $2 | $0.25 |", ["demo"])
