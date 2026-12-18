"""Local rollouts. Never persist event bodies or send requests."""
from pathlib import Path, PureWindowsPath
from datetime import datetime
from contextlib import closing
from functools import lru_cache
from compression import zstd
import io, os, sqlite3, time, json
root=Path(os.environ.get('CODEX_HOME') or Path.home()/'.codex').resolve()
dirs=[root/'sessions',root/'archived_sessions']
cache={}
def values(d):
    return tuple(max(0,int(d.get(k) or 0)) for k in ('input_tokens','cached_input_tokens','output_tokens','reasoning_output_tokens'))

def start_offset(f,size,cutoff):
    if not size or not cutoff:return 0
    def stamp():
        h=f.read(55)
        if not h.startswith(b'{"timestamp":"'):return 0
        try:return datetime.fromisoformat(h.split(b'"')[3].decode()).timestamp()
        except (ValueError,IndexError,UnicodeError):return 0
    f.seek(0)
    if stamp()>=cutoff:return 0
    lo,hi=0,size
    while hi-lo>262144:
        mid=(lo+hi)//2
        f.seek(mid)
        f.readline()
        pos=f.tell()
        ts=stamp() if pos<size else float('inf')
        if not ts:return 0
        if ts>=cutoff:hi=mid
        else:lo=pos
    return lo

def scan(path,tid,model,cutoff=0):
    st=path.stat()
    packed=path.suffix=='.zst'
    key=(st.st_ino,st.st_size,st.st_mtime_ns)
    old=cache.get(tid)
    if old and old[:2]==(path,key):return old[2]
    if old and old[0]==path and not packed and old[1][0]==key[0] and old[1][1]<key[1]:
        rows,offset,prev,model,start,active,last=old[2:]
    else:rows,offset,prev,start,active,last=[],0,None,0,False,0
    with (io.BufferedReader(zstd.open(path,'rb'),1048576) if packed else path.open('rb',buffering=1048576)) as f:
        if not packed:
            if not old or rows is not old[2]:
                offset=start_offset(f,st.st_size,cutoff)
            f.seek(offset)
        while True:
            line=f.readline(256)
            if not line:break
            if not line.endswith(b'\n'):
                if any(k in line for k in (b'"token_count"',b'"turn_context"',b'"task_started"',b'"task_complete"',b'"turn_aborted"')):
                    line+=f.readline()
                else:
                    while line and not line.endswith(b'\n'):line=f.readline(65536)
                    if not line:break
                    if not packed:offset=f.tell()
                    continue
            if not packed:
                if not line.endswith(b'\n'):break
                offset=f.tell()
            h=line[:240]
            if not (b'"token_count"' in h or b'"turn_context"' in h or b'"task_started"' in h or b'"task_complete"' in h or b'"turn_aborted"' in h):continue
            try:
                e=json.loads(line)
                d=e['payload']
                if e['type']=='turn_context':
                    model=d.get('model') or model
                    continue
                if e['type']!='event_msg':continue
                kind=d.get('type')
                ts=int(datetime.fromisoformat(e['timestamp']).timestamp())
                last=ts
                if kind=='task_started':
                    start=len(rows);active=True
                if kind in ('task_complete','turn_aborted'):
                    elapsed=(d.get('duration_ms') or 0)/1000
                    if active and kind=='task_complete' and elapsed>=0.5 and len(rows)>start:
                        output=sum(x[5] for x in rows[start:])
                        if output>=50 and all(x[2]==model for x in rows[start:]):
                            rows[-1][7:]=[elapsed,output]
                    active=False
                if kind!='token_count':continue
                info=d.get('info') or {}
                if not info.get('total_token_usage'):continue
                curr=values(info['total_token_usage'])
                if curr==prev:continue
                if prev and curr[0]>=prev[0] and curr[2]>=prev[2]:
                    v=[max(0,a-b) for a,b in zip(curr,prev)]
                else:v=values(info.get('last_token_usage') or info['total_token_usage'])
                prev=curr
                if v[0]+v[2]:rows.append([ts,tid,model,v[0],min(v[0],v[1]),v[2],min(v[2],v[3])])
            except (ValueError,TypeError,KeyError,AttributeError,OverflowError):continue
    cache[tid]=(path,key,rows,offset,prev,model,start,active,last)
    return rows

import hashlib
CACHE_DIR=Path(os.environ['LOCALAPPDATA'])/'CodexTokenPanel'/'metrics-v1'
def cached_rows(path,tid,model,cutoff,week):
    st=path.stat()
    key=(st.st_ino,st.st_size,st.st_mtime_ns)
    directory=CACHE_DIR if week else CACHE_DIR/'history'
    fn=directory/(hashlib.sha256(str(path).encode()).hexdigest()+'.json')
    if tid not in cache or coverage.get(tid,0)>cutoff:
        try:
            k,lower,items,off,prev,m,start,active,last=json.loads(fn.read_bytes())
            if lower<=cutoff and (tuple(k)==key or (path.suffix=='.jsonl' and k[0]==key[0] and k[1]<key[1])):
                coverage[tid]=lower
                cache[tid]=(path,tuple(k),items,off,tuple(prev) if prev else None,m,start,active,last)
        except (OSError,ValueError,TypeError,IndexError,KeyError):pass
    if cutoff<coverage.get(tid,0):cache.pop(tid,None)
    before=cache.get(tid)
    r=scan(path,tid,model,cutoff)
    if not before or before[2] is not cache[tid][2]:coverage[tid]=cutoff
    if before is not cache[tid]:
        _,k,items,off,prev,m,start,active,last=cache[tid]
        lower=cutoff if week else coverage[tid]
        i=next((j for j,row in enumerate(items) if row[0]>=lower),len(items))
        if active:i=min(i,start)
        try:
            directory.mkdir(parents=True,exist_ok=True)
            tmp=fn.with_suffix('.'+str(os.getpid())+'.tmp')
            tmp.write_text(json.dumps([k,lower,items[i:],off,prev,m,max(0,start-i),active,last],separators=(',',':')),'utf8')
            tmp.replace(fn)
        except OSError:pass
    return r

@lru_cache(maxsize=1024)
def session_owner(path, tid):
    """A review log may identify its root even after the direct parent was removed."""
    with (zstd.open(path, 'rb') if path.suffix == '.zst' else path.open('rb')) as f:
        record = json.loads(f.readline(2 * 1024 * 1024))
    meta = record.get('payload') or {}
    if record.get('type') != 'session_meta' or meta.get('id') != tid:
        return None
    for key in ('session_id', 'parent_thread_id'):
        owner = meta.get(key)
        if isinstance(owner, str) and owner and owner != tid:
            return owner
    return None

def catalog(db):
    g={}
    try:
        with closing(sqlite3.connect((root/'.codex-global-state.sqlite').as_uri()+'?mode=ro',uri=True,timeout=.3)) as c:
            g={k:json.loads(v) for k,v in c.execute("select key,value from settings where key in ('local-projects','project-order','thread-project-assignments','projectless-thread-ids','app-server-project-id-by-legacy-project-id-by-host')")}
    except (sqlite3.Error,ValueError):pass
    ids=g.get('app-server-project-id-by-legacy-project-id-by-host',{}).get('local:'+str(root),{})
    names=dict(db.execute('select id,name from projects order by position'))
    local=g.get('local-projects',{})
    reverse={v:k for k,v in ids.items() if v in names}
    projects={k:local[k]['name'] for k in list(g.get('project-order',[]))+list(local) if k in local}
    for k,v in names.items():
        if reverse.get(k) not in projects and v not in projects.values():projects[k]=v
    edges=dict(db.execute('select child_thread_id,parent_thread_id from thread_spawn_edges'))
    agent_logs = {}
    info={}; singles={}
    for tid,title,src,pid,arch,kind,raw in db.execute("""select id,coalesce(nullif(name,''),title),source,project_id,archived,thread_source,rollout_path from threads order by updated_at desc"""):
        a=g.get('thread-project-assignments',{}).get(tid,{})
        pid=reverse.get(pid,pid) or a.get('projectId')
        if tid in g.get('projectless-thread-ids',[]):pid=None
        try:edges[tid]=json.loads(src)['subagent']['thread_spawn']['parent_thread_id']
        except (TypeError,ValueError,KeyError):pass
        if kind in ('subagent', 'guardian_review') and not edges.get(tid) and raw:
            agent_logs[tid] = raw
        label=' '.join((title or '').split())[:90]
        info[tid]=(label or tid[:8],pid)
        if not pid and not arch and label and tid not in edges and src in ('vscode','cli','appServer') and kind in (None,'user') and raw:
            path=Path(raw)
            if 'archived_sessions' not in path.parts and (path.is_file() or path.with_suffix('.jsonl.zst').is_file()):
                singles[tid]=label
    # Resolve against the whole catalog, even when only a child ran in the selected range.
    owners = {}
    def group(tid):
        seen = set()
        while tid not in seen:
            if tid in owners:
                tid = owners[tid]
                break
            seen.add(tid)
            parent = edges.get(tid)
            if not parent and tid in agent_logs:
                try:
                    path = Path(agent_logs[tid].removeprefix('\\\\?\\'))
                    if not path.is_file():
                        path = path.with_suffix('.jsonl.zst')
                    path = path.resolve(strict=True)
                    if any(path.is_relative_to(d) for d in dirs) and path.name.endswith(('.jsonl', '.jsonl.zst')):
                        parent = session_owner(path, tid)
                except (OSError, EOFError, RuntimeError, ValueError, AttributeError, zstd.ZstdError):
                    pass
            if not parent:
                break
            tid = parent
        for member in seen:
            owners[member] = tid
        pid=info.get(tid,('',None))[1]
        if pid in projects:return 'p:'+pid,projects[pid],tid
        return 't:'+tid,'未归入项目',tid
    return projects,singles,info,edges,group

coverage={}
last_cutoff=None
def snapshot(all_time=False,days=7):
    global last_cutoff
    cutoff=0 if all_time else int(time.time())-days*86400

    last_cutoff=cutoff
    dbfile=max(root.glob("state_[0-9]*.sqlite"),key=lambda x:x.stat().st_mtime)
    with closing(sqlite3.connect(dbfile.as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
        projects,singles,info,edges,group=catalog(db)
        tasks=db.execute("SELECT id,rollout_path,model,tokens_used,updated_at FROM threads WHERE updated_at>=? ORDER BY updated_at DESC",(cutoff,)).fetchall()
        if all_time or days>7:
            valid_ids={r[0] for r in db.execute('SELECT id FROM threads')}
            for stale in cache.keys()-valid_ids:
                cache.pop(stale,None)
                coverage.pop(stale,None)
    if days==7 and not all_time and CACHE_DIR.exists():
        keep={hashlib.sha256(str(Path(t[1].removeprefix('\\\\?\\'))).encode()).hexdigest() for t in tasks if t[1]}
        for entry in CACHE_DIR.glob('*.json'):
            if len(entry.stem)==64 and entry.stem not in keep and set(entry.stem)<=set('0123456789abcdef'):
                try:entry.unlink()
                except OSError:pass
    if all_time:
        keep_history=set()
    rows,threads,missing=[],{},0
    conversation_ids = {}
    for tid,raw,model,total,updated in tasks:
        try:
            if not raw:raise OSError()
            path=Path(raw.removeprefix('\\\\?\\'))
            if not path.is_file():path=path.with_suffix('.jsonl.zst')
            f=path.resolve(strict=True)
            if not any(f.is_relative_to(d) for d in dirs) or not f.name.endswith(('.jsonl','.jsonl.zst')):raise OSError()
            if all_time:keep_history.add(hashlib.sha256(str(f).encode()).hexdigest())
            r=cached_rows(f,tid,model or '未知模型',cutoff,days==7 and not all_time)
        except (OSError,EOFError,RuntimeError,ValueError,zstd.ZstdError):
            missing+=int(bool(total))
            continue
        key,proj,owner=group(tid)
        if owner != tid:
            conversation_ids[tid] = owner
        active=cache[tid][-2] and time.time()-max(updated,cache[tid][-1])<900
        threads[tid]=[info[tid][0],proj,edges.get(tid,''),updated,active,cache[tid][5],key]
        rows.extend(x for x in r if x[0]>=cutoff)
    if all_time and not missing:
        for entry in (CACHE_DIR/'history').glob('*.json'):
            if len(entry.stem)==64 and entry.stem not in keep_history and set(entry.stem)<=set('0123456789abcdef'):
                try:entry.unlink()
                except OSError:pass
    note='按本地用量事件去重，记录数不等于 API 请求数。'
    if missing:note+=f' 缺少 {missing} 个会话的日志。'
    # Keep the per-agent IDs and direct parents intact for live monitoring.
    other_titles = {
        owner: info[owner][0] if owner in info else '未收录的主对话（' + owner[-6:] + '）'
        for owner in set(conversation_ids.values()) - threads.keys()
    }
    return dict(rows=sorted(rows),threads=threads,note=note,all=all_time,days=days,
                projects=projects,singles=singles,conversationIds=conversation_ids,otherTitles=other_titles)
