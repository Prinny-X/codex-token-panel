"""Read-only orphan detection. Never accept filesystem paths from the view."""
from pathlib import Path
import os, re, stat, time, sqlite3, json
from collections import defaultdict
from contextlib import closing
from usage import root, CACHE_DIR
from disk_inventory import _SECURITY, _DATABASE, _BACK

ID=re.compile(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}',re.I)
BID=re.compile(rb'[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}')
DOCS=Path.home()/'Documents/Codex'
def sql(path):
    return closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=2))

def anchors():
    keep=set()
    paths=set()
    roots=set()
    with sql(max(root.glob('state_[0-9]*.sqlite'),key=lambda p:p.stat().st_mtime)) as state:
        for tid,path,cwd in state.execute('select id,rollout_path,cwd from threads'):
            keep.add(tid)
            if cwd:roots.add(Path(cwd.removeprefix('\\\\?\\')))
            if path:paths.add(Path(path.removeprefix('\\\\?\\')))
        if not keep:raise ValueError('missing thread index')
        for edge in state.execute('select parent_thread_id,child_thread_id from thread_spawn_edges'):
            keep.update(edge)
        for v, in state.execute('select payload from thread_attachments'):
            keep.update(ID.findall(str(v)))
        projects={x for x, in state.execute('select id from projects')}
        old={x for x, in state.execute('select project_id from project_idempotency_keys')}
        roots.update(Path(x.removeprefix('\\\\?\\')) for x, in state.execute('select path from project_roots'))
    with sql(root/'sqlite/codex.db') as app:
        for tid,cwd,pid in app.execute('select thread_id,cwd,project_id from local_thread_catalog where missing_candidate=0'):
            keep.add(tid)
            if pid:projects.add(pid)
            if cwd:roots.add(Path(cwd.removeprefix('\\\\?\\')))
    with sql(root/'.codex-global-state.sqlite') as settings:
        data={k:json.loads(v) for k,v in settings.execute("""select key,value from settings where key like '%thread-projectless-output-directories:%'
        or key in ('local-projects','thread-project-assignments','app-server-project-id-by-legacy-project-id-by-host','projectless-thread-ids')""")}
    projects.update(data['local-projects'])
    for v in data['local-projects'].values():
        roots.update(Path(x) for x in v.get('rootPaths',[]))
    mapping=data.get('app-server-project-id-by-legacy-project-id-by-host',{}).get('local:'+str(root),{})
    gone=old-projects
    gone.update(k for k,v in mapping.items() if k not in projects and v in gone)
    assigns=data.get('thread-project-assignments',{})
    known=set(assigns)|set(data.get('projectless-thread-ids',[]))
    linked=defaultdict(set)
    for k,v in data.items():
        if 'thread-projectless-output-directories:' not in k:continue
        for tid,path in v.items():
            if not isinstance(path,str) or not ID.fullmatch(tid):continue
            p=Path(path)
            if p.name=='outputs' and p.parent.parent.parent==DOCS and re.fullmatch(r'\d{4}-\d\d-\d\d',p.parent.parent.name):
                linked[p.parent].add(tid)
                known.add(tid)
    for line in (root/'session_index.jsonl').read_text('utf-8-sig').splitlines():
        if line.strip():keep.add(json.loads(line)['id'])
    keep.update(p.stem for p in (root/'thread-writer-locks').glob('*.lock'))
    keep.add(os.getenv('CODEX_THREAD_ID'))
    keep.update(projects)
    for p in root.glob('thread_history_[0-9]*.sqlite'):
        with sql(p) as hist:
            for table in ('thread_history_projection_state','thread_turns','thread_items','thread_realtime_items'):
                keep.update(x for x, in hist.execute('select distinct thread_id from '+table))
    return keep,roots,paths,known,gone,linked,assigns

def unlinked(p):
    return all(not (x.lstat().st_file_attributes&stat.FILE_ATTRIBUTE_REPARSE_POINT) for x in (p,*p.parents))

def walk(p):
    if not p.exists() or not unlinked(p):return
    stack=[p]
    while stack:
        x=stack.pop()
        st=x.lstat()
        if st.st_file_attributes&stat.FILE_ATTRIBUTE_REPARSE_POINT:continue
        if stat.S_ISDIR(st.st_mode):
            if (x/'.git').exists() or x.name.lower() in ('.git','.svn','.venv','node_modules','.ssh','.codex'):continue
            stack.extend(x.iterdir())
        elif stat.S_ISREG(st.st_mode):yield x,st

def scan():
    keep,roots,paths,known,gone,linked,assigns=anchors()
    limit=time.time()-86400
    candidates={}
    def offer(p,st,owner,kind,scope):
        if st.st_nlink!=1 or max(st.st_mtime,st.st_ctime)>limit:return
        if _SECURITY.search(p.name) or _DATABASE.search(p.name) or any(_BACK.search(x) for x in p.relative_to(scope.parent).parts):return
        if p.suffix.lower() in ('.lock','.sav','.save','.tmp','.bak','.pem','.key'):return
        if any(q in roots for q in [p,*p.parents] if q not in (Path.home(),DOCS,root,Path.home()/'Documents',Path(root.anchor))):return
        if p.is_relative_to(DOCS) and p.suffix.lower() in {'.gd','.cs','.cpp','.c','.h','.py','.ps1','.ts','.js','.cmd','.bat','.sln','.csproj','.gitignore','.gdshader','.tscn','.godot','.uproject','.uasset','.dll'}:return
        candidates[p]=(st,owner,kind,scope)
    for area in ('sessions','archived_sessions'):
        for p,st in walk(root/area):
            match=re.fullmatch(r'rollout-.+?('+ID.pattern+r')\.jsonl(?:\.zst)?',p.name)
            if not match:continue
            tid=match[1]
            if p in paths or tid in keep:continue
            if p.suffix=='.jsonl' and st.st_size<1048576 and not p.read_bytes().strip(b'\0'):
                offer(p,st,tid,'空白会话日志',p)
            else:
                # A surviving transcript may still be recoverable. Protect its assets.
                keep.add(tid)
    for area,n,kind in [('generated_images',0,'生成图片'),('visualizations',3,'可视化'),('plans',0,'计划文件'),
                        ('browser/sessions',0,'浏览器状态'),('cache/computer-use/interrupts',0,'工具缓存'),
                        ('tui-thread-reference-capabilities',0,'会话引用缓存'),('cache/projects',0,'项目缓存')]:
        base=root/area
        if not base.exists() or not unlinked(base):continue
        for p,st in walk(base):
            parts=p.relative_to(base).parts
            if len(parts)<=n:continue
            owner=parts[n] if len(parts)>n+1 else p.stem
            if not ID.fullmatch(owner) or owner in keep:continue
            if area=='cache/projects' and owner not in gone:continue
            if area=='browser/sessions' and p.suffix!='.toml':continue
            if area=='generated_images' and p.suffix.lower() not in ('.png','.jpg','.webp','.jpeg','.gif'):continue
            if owner in gone or assigns.get(owner,{}).get('projectId') in gone:label='已移除项目 · '+kind
            else:label=kind
            offer(p,st,owner,label,base.joinpath(*parts[:n+1]))
    for job,owners in linked.items():
        if owners&keep or not job.exists() or not unlinked(job) or (job/'.git').exists():continue
        if any(q==job or job in q.parents or q in job.parents and q.is_relative_to(DOCS) for q in roots):continue
        for folder in ('work','tmp','outputs'):
            for p,st in walk(job/folder):
                offer(p,st,sorted(owners)[0],'任务交付物' if folder=='outputs' else '任务工作文件',job)
    for p,st in walk(CACHE_DIR):
        if not re.fullmatch('[a-f0-9]{64}[.]json',p.name) or st.st_size>64*1024*1024:continue
        try:
            rows=json.loads(p.read_bytes())[2]
            if not rows:continue
            owner=rows[0][1]
            if ID.fullmatch(owner) and owner not in keep and all(r[1]==owner for r in rows):
                offer(p,st,owner,'用量统计缓存',p)
        except (TypeError,ValueError,IndexError,KeyError):continue
    if not candidates:return []
    # Never remove output bundles referenced from a surviving chat.
    check={owner.encode() for st,owner,kind,scope in candidates.values()}
    jobs={p:('/'.join(p.parts[-2:]).lower()).encode() for p in linked if any(v[3]==p for v in candidates.values())}
    seen=set()
    if candidates:
        for histfile in root.glob('thread_history_[0-9]*.sqlite'):
            with sql(histfile) as history:
                for raw, in history.execute('select cast(item_json as blob) from thread_items'):
                    if not raw:continue
                    if b'-' in raw and (b'generated_images' in raw or b'visualizations' in raw or b'plans' in raw or b'.codex' in raw):
                        seen.update(i.lower() for i in BID.findall(raw) if i.lower() in check)
                    if jobs and (b'Codex' in raw or b'codex' in raw):
                        text=re.sub(rb'[/\\]+',b'/',raw.lower())
                        for job,part in jobs.items():
                            if part+b'/' in text:seen.add(job)
    keep2,roots2,paths2,_,gone2,linked2,_=anchors()
    if (keep2-keep)&{x[1] for x in candidates.values()} or roots2-roots or gone-gone2 or linked!=linked2:raise ValueError('index changed')
    result=[]
    for p,(st,owner,label,scope) in candidates.items():
        if owner in keep2 or owner.encode() in seen or scope in seen or p in paths2:continue
        result.append((p,st,label+' · '+p.name))
    return result
