"""Offline tests using a disposable Codex home and synthetic rollouts."""
import json
import os
import plistlib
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
    import desktop_activity
    from model_usage import Meter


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

    def test_reported_model_and_mirror_across_cache_reload(self):
        stamp = datetime.fromtimestamp(self.now, timezone.utc).isoformat()
        def line(kind, **payload):
            return json.dumps(dict(timestamp=stamp, type=kind, payload=payload)) + "\n"
        record = line("token_usage_record", model="served", response_id="one",
                      usage={"input_tokens": 10}, thread_token_usage={"input_tokens": 10})
        path = self.add_thread("demo", line("turn_context", model="requested")+record,
                               self.now)
        first = usage.snapshot()["rows"]
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0][2:4], ["served", 10])
        self.assertEqual(first[0][9:], ["record", "requested"])
        self.assertEqual(live.live("demo")["model"], "served")
        usage.cache.clear()
        usage.coverage.clear()
        with path.open("a", encoding="utf-8") as f:
            f.write(record + event(self.now, 10, 40, self.now + 60))
            f.write(line("token_usage_record", model="second", response_id="two",
                         usage={"input_tokens": 5}, thread_token_usage={"input_tokens": 15}))
            f.write(event(self.now, 15, 45, self.now + 60))
        rows = usage.snapshot()["rows"]
        self.assertEqual([r[2:4] for r in rows], [["served", 10], ["second", 5]])
        result = live.live("demo")
        self.assertEqual(result["turnModels"], {"served": [10,0,0,0], "second": [5,0,0,0]})
        self.assertEqual(result["turn"][0], 15)
        self.assertEqual(result["rateLimits"][0]["used"], 45)

    def test_reroute_is_scoped_to_one_turn(self):
        meter = Meter("requested")
        meter.consume("task_started", {"turn_id":"a"})
        meter.consume("model_reroute", {"turn_id":"a", "to_model":"served"})
        meter.consume("turn_context", {"turn_id":"a", "model":"requested"})
        count = {"info":{"total_token_usage":{"input_tokens":10}}}
        self.assertEqual(meter.consume("token_count", count)[0], 10)
        self.assertEqual((meter.model,meter.source), ("served","route"))
        meter.consume("task_started", {"turn_id":"b"})
        meter.consume("model_rerouted", {"turn_id":"a", "to_model":"stale"})
        meter.consume("token_usage_record", {"usage":{"input_tokens":5}})
        self.assertEqual((meter.model,meter.source), ("requested","setting"))

    def test_compaction_mirror_does_not_duplicate_record(self):
        meter = Meter("requested")
        def record(n, total):
            return meter.consume("token_usage_record", {"usage":{"input_tokens":n},
                "thread_token_usage":{"input_tokens":total}})
        def mirror(n, total):
            return meter.consume("token_count", {"info":{"last_token_usage":{"input_tokens":n},
                "total_token_usage":{"input_tokens":total}}})
        self.assertEqual(record(75, 100)[0], 75)
        self.assertIsNone(mirror(75, 90))
        self.assertEqual(record(20, 120)[0], 20)
        self.assertIsNone(mirror(20, 110))
        self.assertEqual(mirror(4, 114)[0], 4)


class VoiceTests(unittest.TestCase):
    def test_voice_activity_is_separate_from_model_tokens(self):
        home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(home)}))
        self.assertIsNone(desktop_activity.voice_activity(home, 0))
        store = home / 'skydive/tasks/com.openai.skydive.sample/profile'
        store.mkdir(parents=True)
        file = home/'Packages/OpenAI.Codex_2p2nqsd0c76g0/LocalCache/Local/com.openai.skydive.windows.plist'
        file.parent.mkdir(parents=True)
        file.write_bytes(plistlib.dumps({'skydive.startupModels': {'models': {
            'default':'fast', 'options':[{'id':'fast','model':'sd-fast'}]}}}))
        with closing(sqlite3.connect(store/'primary.sqlite3')) as db:
            db.execute("create table tasks(record blob)")
            for stamp, source in [(1,'spoken_summary'), (4,'other'), (6,'spoken_summary')]:
                obj = dict(source=source, created=stamp, title='private', request='private')
                db.execute("insert into tasks values (?)",(json.dumps(obj).encode(),))
            db.commit()
        self.assertEqual(desktop_activity.voice_activity(home, 2), {'created':[6], 'defaultModel':'sd-fast'})

    def test_background_usage_requires_real_desktop_token_event(self):
        home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(home)}))
        directory = desktop_activity.desktop_dir()/'Codex/Logs/2026/01/01'
        directory.mkdir(parents=True)
        text = ('2026-01-01T01:02:03.321Z info [ephemeral-generation] ephemeral_generation_token_usage '
                'event=ephemeral_generation_token_usage feature=thread_title inputTokens=9 '
                'model=demo outputTokens=1 status=success totalTokens=10\n')
        log = directory/'codex-desktop-sample.log'
        log.write_text(text + text + text.replace('totalTokens=10','totalTokens=100')
                       + text.replace('[ephemeral-generation]','[other]'),encoding='ascii')
        rows = desktop_activity.background_activity(0)
        self.assertEqual([r[1:] for r in rows], [('demo', 'thread_title', 10)])
        self.assertEqual(desktop_activity.background_activity(rows[0][0]+1), [])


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
