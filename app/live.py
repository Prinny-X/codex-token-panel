"""Read Codex usage telemetry, caching offsets and counts only. Python 3.14+."""
import json
import os
import sqlite3
import time
import io
from collections import OrderedDict, deque
from contextlib import closing
from datetime import datetime
from functools import lru_cache
from math import isfinite
from pathlib import Path
from threading import RLock
from compression import zstd

_home = Path(os.getenv("CODEX_HOME") or Path.home()/".codex").resolve()
_lock = RLock()
_cache = OrderedDict()
_keys = ("input_tokens","cached_input_tokens","output_tokens","reasoning_output_tokens")
_wanted = (b'"task_started"', b'"turn_context"', b'"task_complete"', b'"turn_aborted"', b'"token_count"')
_note = "速度按轮次耗时估算，含工具调用。首字延迟来自已完成轮次。"

def _limits(raw):
    if not isinstance(raw, dict) or raw.get("limit_id") not in (None, "", "codex"):
        return []
    result = []
    for key in ("primary","secondary"):
        entry = raw.get(key)
        if not isinstance(entry,dict) or entry.get("used_percent") is None:
            continue
        used = entry["used_percent"]
        reset = entry.get("resets_at")
        mins = entry.get("window_minutes")
        if not isinstance(used, (int, float)) or not isfinite(used) or used < 0:
            continue
        if reset is not None and (not isinstance(reset, (int, float)) or not isfinite(reset)):
            continue
        if mins is not None and (not isinstance(mins, int) or mins < 0):
            continue
        if not mins:
            name = "主要额度" if key=="primary" else "次要额度"
        elif mins % 1440 == 0:
            name = f"{mins//1440} 天额度"
        elif mins % 60 == 0:
            name = f"{mins//60} 小时额度"
        else:
            name = f"{mins} 分钟额度"
        result.append(dict(name=name, minutes=mins, used=used, reset=reset))
    return result

def _seconds(value):
    return round(value/1000,3) if isinstance(value,(int,float)) and value>=0 else None

def _rate(count,elapsed):
    return round(count/elapsed,2) if count and elapsed and elapsed>=0.01 else None

def _counts(obj):
    return [max(0,int(obj.get(k) or 0)) for k in _keys]

class _State:
    def __init__(self,tid,model):
        self.id=tid
        self.model=model
        self.window=self.context=self.ttft=self.duration=self.effort=None
        self.started=self.updated=self.lastAt=self.tick=0
        self.status="unknown"
        self.turn=[0]*4
        self.last=[0]*4
        self.total=None
        self.limits=[]
        self.limits_at=0
        self.history=deque(maxlen=60)
        self.turns=deque(maxlen=20)
        self.offset=0
        self.key=None

    def apply(self,event):
        p=event["payload"]
        typ=event["type"]
        op=p.get("type") if typ=="event_msg" else typ
        stamp=datetime.fromisoformat(event["timestamp"]).timestamp()
        if op=="task_started":
            self.status="active"
            self.turn=[0]*4
            self.ttft=self.duration=None
            self.started=self.tick=stamp
            self.window=p.get("model_context_window") or self.window
        elif op=="turn_context":
            self.model=p.get("model") or self.model
            self.effort=p.get("effort")
        elif op in ("task_complete","turn_aborted"):
            self.status="completed" if op=="task_complete" else "aborted"
            self.duration=_seconds(p.get("duration_ms"))
            if self.duration is None and self.started:
                self.duration=round(max(0,stamp-self.started),3)
            self.ttft=_seconds(p.get("time_to_first_token_ms"))
            if self.status=="completed" and (self.turn[0] or self.turn[2]):
                self.turns.append([int(stamp),_rate(self.turn[2],self.duration),self.ttft,*self.turn,self.duration])
            self.started=0
        elif op=="token_count":
            limits=p.get("rate_limits")
            if limits:
                fresh=_limits(limits)
                # Quota-only updates may repeat the previous token totals.
                if fresh and stamp >= self.limits_at:
                    self.limits=fresh
                    self.limits_at=stamp
            info=p.get("info") or {}
            if not info.get("total_token_usage"):
                return
            self.window=info.get("model_context_window") or self.window
            current=_counts(info["total_token_usage"])
            if current==self.total:
                return
            last=info.get("last_token_usage")
            if self.total and all(current[i]>=self.total[i] for i in (0,2)):
                delta=[max(0,a-b) for a,b in zip(current,self.total)]
            elif last:
                delta=_counts(last)
            else:
                delta=current
            self.total=current
            if not delta[0] and not delta[2]:
                return
            delta[1]=min(delta[0],delta[1])
            delta[3]=min(delta[2],delta[3])
            self.last=_counts(last) if last else delta
            self.context=(last.get("total_tokens") or self.last[0]+self.last[2]) if last else None
            self.lastAt=stamp
            self.turn=[a+b for a,b in zip(self.turn,delta)]
            self.history.append([int(stamp),delta[2],_rate(delta[2],stamp-self.tick) if self.tick else None])
            self.tick=stamp
        else:
            return
        self.updated=stamp

    def result(self,note=_note):
        status=self.status
        duration=self.duration
        if status=="active":
            now=time.time()
            if now-self.updated>1800:
                status="stale"
            else:
                duration=round(max(0,now-self.started),3)
        return dict(id=self.id,model=self.model,effort=self.effort,context=self.context,
            window=self.window,speed=_rate(self.turn[2],duration),
            ttft=self.ttft,duration=duration,active=status=="active",status=status,
            updated=int(self.updated),lastAt=int(self.lastAt),history=list(self.history),
            last=self.last,turn=self.turn,turns=list(self.turns),note=note)

def _read(path,tid,model):
    st=path.stat()
    key=(path,st.st_ino,st.st_size,st.st_mtime_ns)
    cached=_cache.pop(tid,None)
    packed=path.suffix==".zst"
    if cached and cached.key==key:
        _cache[tid]=cached
        return cached
    if cached and not packed and cached.key[:2]==key[:2] and key[2]>cached.key[2]:
        state=cached
    else:
        state=_State(tid,model)
    with (io.BufferedReader(zstd.open(path,"rb"),2**20) if packed else path.open("rb",buffering=2**20)) as f:
        if not packed:
            if not state.offset:
                from usage import start_offset
                state.offset=start_offset(f,st.st_size,time.time()-604800)
            f.seek(state.offset)
        for line in f:
            if not packed:
                if not line.endswith(b"\n"):
                    break
                state.offset+=len(line)
            head=line[:200]
            if not any(k in head for k in _wanted):
                continue
            try:
                state.apply(json.loads(line))
            except (ValueError,TypeError,AttributeError,KeyError,OverflowError):
                continue
    state.key=key
    _cache[tid]=state
    if len(_cache)>12:
        _cache.popitem(last=False)
    return state

def _log_path(raw):
    log = Path(raw.removeprefix("\\\\?\\"))
    if not log.is_file():
        log = log.with_suffix(".jsonl.zst")
    log = log.resolve(strict=True)
    if not any(log.is_relative_to(_home/d) for d in ("sessions", "archived_sessions")) or not log.name.endswith((".jsonl", ".jsonl.zst")):
        raise OSError("Unexpected path")
    return log

_log_errors = (OSError, EOFError, AttributeError, ValueError, RuntimeError, zstd.ZstdError)

@lru_cache(maxsize=256)
def _quota_snapshot(log, tid, model, file_version):
    # Keep only the snapshot when the full per-thread state leaves the live cache.
    state = _read(log, tid, model)
    return state.limits_at, state.limits

def _latest_quota(records, now):
    # Opening an old chat updates its database timestamp, not its quota event.
    candidates = []
    for tid, raw, model in records:
        try:
            log = _log_path(raw)
            st = log.stat()
            candidates.append((st.st_mtime, tid, log, model, (st.st_ino, st.st_size, st.st_mtime_ns)))
        except _log_errors:
            continue
    latest, limits = 0, []
    for modified, tid, log, model, version in sorted(candidates, reverse=True):
        if modified + 2 < latest:
            break
        try:
            stamp, snapshot = _quota_snapshot(log, tid, model, version)
        except _log_errors:
            continue
        if stamp > latest:
            latest, limits = stamp, snapshot
    # Keep one coherent snapshot. Never revive an older window after a reset.
    current = [limit for limit in limits if limit["reset"] is None or limit["reset"] > now]
    return int(latest), current

def live(thread_id=None):
    with _lock:
        recent = []
        now = time.time()
        try:
            path=max(_home.glob("state_[0-9]*.sqlite"),key=lambda f:f.stat().st_mtime_ns)
            with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=1)) as db:
                sql="SELECT id, rollout_path, model FROM threads WHERE "
                if thread_id:
                    record=db.execute(sql+"id=?",(thread_id,)).fetchone()
                else:
                    record=db.execute(sql+"""archived=0 AND agent_role IS NULL AND source NOT LIKE '%subagent%'
                        AND rollout_path<>'' ORDER BY updated_at DESC, created_at DESC LIMIT 1""").fetchone()
                recent = db.execute("""SELECT id, rollout_path, model FROM threads
                    WHERE updated_at >= ? AND rollout_path <> ''""", (now - 604800,)).fetchall()
            if record:
                tid, raw, model = record
                result = _read(_log_path(raw), tid, model).result()
            else:
                result = _State(thread_id,None).result("没有找到可读取的会话。")
        except (sqlite3.Error, *_log_errors):
            result = _State(thread_id,None).result("该会话日志暂不可用。")
        result["rateLimitsAt"], result["rateLimits"] = _latest_quota(recent, now)
        return result
