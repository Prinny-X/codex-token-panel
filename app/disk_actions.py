"""Local-only, snapshot-bound storage actions. No user-supplied filesystem paths."""
import os, time, sqlite3, re, secrets, subprocess, shutil, stat, json
from pathlib import Path
from contextlib import closing
from collections import defaultdict
import disk_inventory as inventory
from usage import root
SESSIONS={'sessions','archived_sessions'}
CLI=Path(os.environ['APPDATA'])/'npm/node_modules/@openai/codex/node_modules/@openai/codex-win32-x64/vendor/x86_64-pc-windows-msvc/bin/codex.exe'

def threads():
    result={}
    try:
        db=max(root.glob('state_[0-9]*.sqlite'),key=lambda p:p.stat().st_mtime)
        with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True,timeout=1)) as conn:
            for tid,path,title,updated,kind in conn.execute("select id,rollout_path,coalesce(nullif(name,''),title),updated_at,thread_source from threads where rollout_path<>''"):
                if not re.fullmatch(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}',tid):continue
                path=Path(path.removeprefix('\\\\?\\'))
                if not path.name.endswith((tid+'.jsonl',tid+'.jsonl.zst')):continue
                label=('子代理 · ' if kind=='subagent' else '')+(' '.join((title or '').split())[:90] or tid[:12])
                result[path]=(tid,label,updated or 0)
                if path.suffix=='.jsonl':result[path.with_suffix('.jsonl.zst')]=result[path]
    except (sqlite3.Error,ValueError,OSError):return {}
    return result

def signature(s):
    return (s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns)

def recycle(paths):
    import pythoncom
    from win32com.shell import shell
    pythoncom.CoInitialize()
    try:
        op=pythoncom.CoCreateInstance(shell.CLSID_FileOperation,None,1,shell.IID_IFileOperation)
        # Request Recycle Bin only, suppress error dialogues. Never retry with unlink.
        op.SetOperationFlags(0x80000|0x40|0x4|0x10|0x400|0x200)
        for p in paths:
            try:op.DeleteItem(shell.SHCreateItemFromParsingName(str(p),None,shell.IID_IShellItem),None)
            except pythoncom.com_error:continue
        op.PerformOperations()
    finally:pythoncom.CoUninitialize()

def delete_thread(tid):
    r=subprocess.run([str(CLI),'delete',tid,'--force'],cwd=str(root),env=dict(os.environ,CODEX_HOME=str(root)),
        stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=50,creationflags=subprocess.CREATE_NO_WINDOW)
    return r.returncode==0

class Storage:
    def __init__(self):
        self.rows={}
        self.ticket=None
        self.sid=''
    def collect(self):
        self.ticket=None
        self.sid=secrets.token_hex(10)
        stats={}
        groups,errors=inventory.scan(stats)
        sessions=threads()
        now=time.time()
        summary=[]
        self.rows={}
        for key,files in groups.items():
            name,note,allowed=inventory.LABELS[key]
            rows=[]
            for p in files:
                s=stats[p]
                reason=''
                tid=''
                title=p.name
                if not allowed:reason='受保护'
                elif s.st_nlink>1:reason='硬链接'
                elif key in SESSIONS:
                    tid,title,updated=sessions.get(p,('',p.name,0))
                    if not tid:reason='未匹配会话索引'
                    elif not CLI.is_file():reason='缺少 Codex CLI'
                    elif max(updated,s.st_mtime)>now-86400 or tid==os.getenv('CODEX_THREAD_ID'):reason='近期活动'
                elif key!='panel_cache' and now-s.st_mtime<3600:reason='最近一小时有修改'
                if not reason and s.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:reason='链接'
                rows.append((p,signature(s),title,reason,tid))
            rows.sort(key=lambda r:-r[1][2])
            self.rows[key]=rows
            summary.append(dict(key=key,name=name,note=note,count=len(rows),size=sum(r[1][2] for r in rows),
                can=sum(r[1][2] for r in rows if not r[3]),allowed=allowed,session=key in SESSIONS))
        drive=shutil.disk_usage(root)
        return dict(sid=self.sid,groups=sorted(summary,key=lambda x:-x['size']),errors=errors,drive=root.drive,free=drive.free,total=drive.total)
    def leftovers(self):
        from residues import scan
        self.ticket=None
        self.rows.pop('residues',None)
        try: found=scan()
        except (OSError,ValueError,sqlite3.Error,KeyError,TypeError):
            return {'error':'无法完整核对会话和项目索引，未清理任何文件。请稍后重试。'}
        rows=sorted(((p,signature(st),name,'','') for p,st,name in found),key=lambda r:-r[1][2])
        self.rows['residues']=rows
        return dict(key='residues',name='疑似残留文件',count=len(rows),size=sum(r[1][2] for r in rows),
                    allowed=True,can=sum(r[1][2] for r in rows),session=False,
                    note='仅列出超过 24 小时且未匹配现有记录的文件。可能包含唯一的交付物，请核对路径。不会删除会话或项目源码。')

    def valid(self,row,lookup):
        p,sig,title,reason,tid=row
        if reason:return False
        try:
            st=p.lstat()
            if signature(st)!=sig or st.st_nlink!=1 or not stat.S_ISREG(st.st_mode):return False
            if any(f.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT for f in (p,*p.parents)):return False
            if tid:
                ident,label,updated=lookup.get(p,('',None,0))
                return ident==tid and label==title and max(updated,st.st_mtime)<time.time()-86400 and tid!=os.getenv('CODEX_THREAD_ID')
            return True
        except OSError:return False
    def run(self,m):
        op=m['op']
        if op=='scan':return self.collect()
        if not self.sid or m.get('sid')!=self.sid:return {'error':'扫描已过期，请重新扫描。'}
        if op=='residues':return self.leftovers()
        key=m.get('group')
        if key not in self.rows:raise ValueError()
        rows=self.rows[key]
        if op=='list':
            return {'items':[[i,str(p),sig[2],int(sig[3]/1e9),title,reason] for i,(p,sig,title,reason,tid) in enumerate(rows)]}
        if key!="residues" and not inventory.LABELS[key][2]:raise ValueError()
        if op=='plan':
            self.ticket=None
            ids=m['ids']
            if not isinstance(ids,list) or not 1<=len(ids)<=len(rows) or len(set(ids))!=len(ids):raise ValueError()

            if any(type(i)!=int or not 0<=i<len(rows) or rows[i][3] for i in ids):raise ValueError()
            selected=[rows[i] for i in ids]
            if key in SESSIONS:
                selected=list({r[4]:r for r in selected}.values())
            token=secrets.token_hex(24)
            self.ticket=(token,time.monotonic()+120,key,selected)
            return dict(token=token,count=len(selected),size=sum(r[1][2] for r in selected),session=key in SESSIONS,
                paths=[str(r[0]) for r in selected],titles=[r[2] for r in selected] if key in SESSIONS else [])
        if op!='commit':raise ValueError()
        ticket,self.ticket=self.ticket,None
        if not ticket or ticket[0]!=m.get('token') or ticket[1]<time.monotonic() or ticket[2]!=key:
            return {'error':'确认已失效，请重新预览。'}
        selected=ticket[3]
        if key=='residues':
            if m.get('confirmResidues') is not True:raise ValueError()
            from residues import scan
            permitted={p for p,st,name in scan()}
        else:
            refreshed,_=inventory.scan({})
            permitted=set(refreshed.get(key,[]))
        lookup=threads() if key in SESSIONS else {}
        valid=[r for r in selected if r[0] in permitted and self.valid(r,lookup)]
        done=[]
        if valid and key in SESSIONS:
            if m.get('confirmSessions') is not True:raise ValueError()
            for row in valid:
                if not self.valid(row,threads()):continue
                try:
                    if delete_thread(row[4]) and not row[0].exists():done.append(row)
                except (OSError,subprocess.SubprocessError):continue
        elif valid:
            for off in range(0,len(valid),100):
                chunk=[r for r in valid[off:off+100] if self.valid(r,{})]
                if not chunk:continue
                try:recycle([r[0] for r in chunk])
                except Exception:pass
                done.extend(r for r in chunk if not r[0].exists())
        self.sid=''
        return dict(done=len(done),failed=len(selected)-len(done),size=sum(r[1][2] for r in done))
