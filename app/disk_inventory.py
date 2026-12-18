"""Read-only inventory of known local Codex locations. Never follows reparse points."""
import os
import re
import stat
import time
from pathlib import Path

LABELS = {
    "sessions": ("对话记录", "含主会话和子代理。清除会影响恢复对话和历史用量统计。", True),
    "archived_sessions": ("归档对话", "清除后可能无法恢复归档对话，历史统计也会受影响。", True),
    "logs": ("诊断日志", "清除后无法再用这些日志排查历史故障。", True),
    "images": ("生成图片", "可能包含唯一原图，清除后对话里的本地图片链接会失效。", True),
    "visualizations": ("可视化与演示", "包含图表、视频和演示程序。清除后相关预览可能失效。", True),
    "backups": ("配置与技能备份", "清除后不能通过这些副本还原旧配置或技能。", True),
    "cache": ("应用缓存", "目录和渲染缓存可重新生成，下次加载可能较慢。", True),
    "temp": ("旧临时文件", "仅包含超过七天的临时副本，请先确认相关任务已结束。", True),
    "project_backups": ("项目与游戏备份", "可能包含修改前的唯一副本，清除会影响回滚。", True),
    "outputs": ("任务交付文件", "包含交付的文档、图片或程序，可能是唯一副本。", True),
    "panel_backups": ("用量面板备份", "清除后无法恢复对应版本的面板。", True),
    "panel_cache": ("用量统计缓存", "不含对话正文，清除后下次统计会重新读取日志。", True),
    "databases": ("历史与运行数据库", "包含对话索引、日志和任务状态，直接删除会破坏数据一致性。", False),
    "worktrees": ("工作树与代码仓库", "可能包含尚未提交的源码和工作进度。", False),
    "runtime": ("插件与运行环境", "包含插件、技能、工具和运行时。", False),
    "settings": ("设置与账号", "包含配置、登录状态、规则和自动化设置。", False),
    "appdata": ("桌面应用数据", "包含浏览器状态、应用数据和近期日志。", False),
    "workspace": ("工作区其他文件", "包含源码、任务材料及无法确认来源的文件。", False),
    "panel": ("面板程序与偏好", "面板运行依赖的程序文件、环境和个人偏好。", False),
    "protected": ("其他受保护文件", "包含记忆、附件、活动文件和未识别数据。", False),
}
_BACK = re.compile(r'(?:^|[-_. ])(?:backups?|bak|备份|before)(?:$|[-_. ])',re.I)
_DATABASE = re.compile(r'\.(?:sqlite3?|db)(?:$|-(?:shm|wal|journal)$)',re.I)
_SECURITY = re.compile(r'^(?:\.env(?:$|[.-])|auth\.json|credentials?\.|id_rsa|id_ed25519)|\.(?:pem|pfx|key|kdbx)$',re.I)
_CACHE = {'codex_app_directory','codex_apps_tools','codex_apps_server_info','remote_plugin_catalog','bundled_plugin_exclusions'}

def _classify(kind,parts,age):
    top,name=parts[0],parts[-1]
    if _SECURITY.search(name) or '.ssh' in parts:return 'settings'
    if kind=='panel' and (top.startswith(('backup-before-','before-redesign-'))):
        return 'panel_backups'
    if kind in ('panel','metrics'):
        return 'panel_cache' if top=='metrics-v1' and re.fullmatch('[0-9a-f]{64}[.]json',name) else 'panel'
    if kind=='desktop':
        if 'logs' in parts and name.endswith(('.log','.log.gz')) and age>86400:return 'logs'
        if any(x in ('gpucache','shadercache','grshadercache','dawncache','code cache','cache_data') for x in parts) and age>86400:return 'cache'
        return 'appdata'
    if _DATABASE.search(name):return 'databases'
    if name.endswith(('.lock','.guard')):return 'protected'
    if kind=='projects':return 'project_backups'
    if kind=='workspace':
        if any(x in ('.agents','.codex','node_modules','venv','.venv') for x in parts):return 'workspace'
        if any(_BACK.search(x) and 'before' not in x for x in parts) or name.endswith('.before'):return 'project_backups'
        return 'outputs' if 'outputs' in parts[:-1] else 'workspace'
    if top in ('sessions','archived_sessions'):
        return top if name.startswith('rollout-') and name.endswith(('.jsonl','.jsonl.zst')) else 'protected'
    if top=='worktrees':return 'worktrees'
    if top in ('config-backups','skill-backups'):return 'backups'
    if top in ('rules','automations','.sandbox-secrets','pets'):return 'settings'
    if top in ('plugins','local-plugins','tools','skills','vendor_imports','node_repl','.sandbox','.tmp','computer-use'):return 'runtime'
    if top=='generated_images':return 'images'
    if top=='visualizations':return 'visualizations'
    if top=='cache' and len(parts)>1 and parts[1] in _CACHE:return 'cache'
    if top in ('log','logs') and name.endswith(('.log','.log.gz')) and age>86400:return 'logs'
    if len(parts)==1:
        if name.startswith('..codex-global-state.json') and '.tmp-' in name and age>604800:return 'temp'
        if _BACK.search(name):return 'backups'
        if name in ('config.toml','agents.md','.codex-global-state.json','agents.override.md','installation_id'):return 'settings'
    if top=='tmp' and name.endswith('.tmp') and age>604800:return 'temp'
    return 'protected'

def _roots():
    home=Path.home()
    local=Path(os.environ['LOCALAPPDATA'])
    docs=home/'Documents'
    yield 'home',Path(os.environ.get('CODEX_HOME') or home/'.codex')
    yield 'projects',docs/'CodexBackups'
    yield 'workspace',docs/'Codex'
    yield 'metrics',local/'CodexTokenPanel'
    yield 'panel',local/'Programs'/'CodexTokenPanel-Lite'
    package=local/'Packages'/'OpenAI.Codex_2p2nqsd0c76g0'
    for sub in ('LocalCache','LocalState','TempState','RoamingState','Settings','AppData','SystemAppData','AC'):
        yield 'desktop',package/sub

def scan(stats=None):
    groups={k:[] for k in LABELS}
    now=time.time()
    errors=0
    seen=set()
    for kind,root in _roots():
        if not root.is_absolute():continue
        try:
            if any(p.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT for p in (root,*root.parents)):continue
        except FileNotFoundError:continue
        except OSError:
            errors+=1
            continue
        stack=[(root,(),False)]
        while stack:
            directory,parts,repo=stack.pop()
            if directory in seen:continue
            seen.add(directory)
            try:
                with os.scandir(directory) as entries:items=list(entries)
                if not repo and any(x.name.lower()=='.git' for x in items):
                    # Some generated workspaces contain an empty .git placeholder.
                    git=directory/'.git'
                    repo=git.is_symlink() or git.is_junction() or git.is_file() or any(git.iterdir())
            except OSError:
                errors+=1
                continue
            for e in items:
                try:
                    s=e.stat(follow_symlinks=False)
                    if s.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:continue
                    path=directory/e.name
                    rel=parts+(e.name.lower(),)
                    if stat.S_ISDIR(s.st_mode):stack.append((path,rel,repo))
                    elif stat.S_ISREG(s.st_mode):
                        group='worktrees' if repo or '.git' in rel else _classify(kind,rel,now-s.st_mtime)
                        if stats is not None and LABELS[group][2]:s=path.lstat()
                        groups[group].append(path)
                        if stats is not None:stats[path]=s
                except OSError:errors+=1
    return groups,errors
