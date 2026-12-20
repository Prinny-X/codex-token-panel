"""Local desktop-only activity. Keep non-conversation data out of billed estimates."""
import os
import plistlib
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from xml.parsers.expat import ExpatError


def desktop_dir():
    return Path(os.environ['LOCALAPPDATA']) / 'Packages/OpenAI.Codex_2p2nqsd0c76g0/LocalCache/Local'


def default_model():
    # A startup preference cannot tell us which model served an individual task.
    file = desktop_dir() / 'com.openai.skydive.windows.plist'
    try:
        if file.stat().st_size > 1024 * 1024:
            return
        models = plistlib.loads(file.read_bytes())['skydive.startupModels']['models']
        for option in models['options']:
            model = option['model']
            if option['id'] == models['default'] and re.fullmatch(r'[\w.-]{1,80}', model):
                return model
    except (OSError, KeyError, TypeError, ValueError, ExpatError, plistlib.InvalidFileException):
        return None


def voice_activity(home, cutoff):
    base = home / 'skydive/tasks'
    try:
        stores = list(base.glob('com.openai.skydive.*/*/primary.sqlite3'))
        # Do not combine separate profiles or follow links out of CODEX_HOME.
        if len(stores) != 1 or stores[0].resolve() != stores[0]:
            return None
        with closing(sqlite3.connect(stores[0].as_uri()+'?mode=ro', uri=True, timeout=.15)) as db:
            db.execute('PRAGMA trusted_schema=OFF')
            times = [int(t) for t, in db.execute("""
                SELECT json_extract(CAST(record AS TEXT), '$.created') AS stamp
                FROM tasks
                WHERE json_extract(CAST(record AS TEXT), '$.source') = 'spoken_summary'
                  AND stamp >= ? ORDER BY stamp
            """, (cutoff,)) if isinstance(t, (int, float)) and 0 < t < 253402300800]
        return dict(created=times, defaultModel=default_model())
    except (sqlite3.Error, OSError, RuntimeError):
        return None


@lru_cache(maxsize=128)
def _desktop_events(path, size, modified):
    # Match only the desktop's own accounting event, never a prompt or a header.
    prefix = b' info [ephemeral-generation] ephemeral_generation_token_usage '
    result = []
    with path.open('rb') as stream:
        for line in stream:
            if prefix not in line[:120] or len(line)>4096 or not line.endswith(b'\n'):
                continue
            try:
                stamp, fields = line.decode('ascii').split(prefix.decode('ascii'), 1)
                dt = datetime.fromisoformat(stamp)
                data = dict(pair.split('=',1) for pair in fields.split())
                if data.get('event')!='ephemeral_generation_token_usage' or data.get('status')!='success':
                    continue
                model, feature = data['model'], data['feature']
                if not all(re.fullmatch(r'[\w.-]{1,100}', s) for s in (model, feature)):
                    continue
                total, inp, out = (int(data[k]) for k in ('totalTokens','inputTokens','outputTokens'))
                if total == inp+out and min(inp,out)>=0 and total>0:
                    result.append((dt.timestamp(),model,feature,total))
            except (KeyError, ValueError, OverflowError, OSError):
                continue
    return tuple(result)


def background_activity(cutoff):
    base = desktop_dir() / 'Codex/Logs'
    records = set()
    try:
        for path in base.glob('*/*/*/codex-desktop-*.log'):
            try:
                st = path.stat()
                if st.st_mtime < cutoff or path.resolve()!=path:
                    continue
                for event in _desktop_events(path, st.st_size, st.st_mtime_ns):
                    if event[0]>=cutoff:
                        records.add(event)
            except (OSError, RuntimeError):
                continue
    except OSError:
        pass
    return sorted(records)
