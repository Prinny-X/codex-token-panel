"""Local read-only MCP App for Codex. No web server or remote dependencies."""
import json, sys, traceback
from pathlib import Path
sys.stdin.reconfigure(encoding="utf-8")
sys.stdout.reconfigure(encoding="utf-8")
uri='ui://codex-meter/dashboard-v2.html'
mime='text/html;profile=mcp-app'
label="Token 用量"
icon={"src":"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E%3Cpath d='M4 20V12M12 20V4M20 20V8' stroke='%233b82f6' stroke-width='3' stroke-linecap='round'/%3E%3C/svg%3E","mimeType":"image/svg+xml"}
resource=dict(uri=uri,name="dashboard",title=label,mimeType=mime)
ui={'entrypoints':[{'type':'thread'},{'type':'global'}],'preferredModelDisplayMode':'fullscreen','preferredDisplayMode':'fullscreen','availableDisplayModes':['inline','fullscreen']}
tools=[]
for name in ['open_usage','usage_data']:
    show=name=='open_usage'
    meta={'ui':{'resourceUri':uri},'ui/resourceUri':uri,'openai/ui':ui} if show else {'ui':{'visibility':['app']},'openai/visibility':'private'}
    tools.append(dict(name=name,title=label if show else '刷新本地统计',description='Open the local Codex token usage dashboard.' if show else 'Read 7-day token counts for the dashboard only.',icons=[icon],inputSchema={'type':'object','properties':{},'additionalProperties':False},annotations=dict(title=label if show else '刷新本地统计',readOnlyHint=True,destructiveHint=False,idempotentHint=True,openWorldHint=False),_meta=meta))
tools[1]['inputSchema']['properties']={'mode':{'type':'string','enum':['live','summary','fortnight','month','all']},'thread':{'type':'string','maxLength':80}}
tools[1]['description']='Refresh local usage and performance metadata in this dashboard.'
tools[0]['_meta']={}
tools[0]['description']='Show the local Token 用量 popup by the Codex Help menu.'
def handle(m,a):
    if m=='initialize':
        if '--auto-start' in sys.argv:
            from launch import start
            start(False)
        return dict(protocolVersion=a['protocolVersion'],capabilities={'tools':{},'resources':{}},serverInfo=dict(name='codex_usage',title=label,icons=[icon],version='2.0.0'))
    if m=='tools/list':return {'tools':tools}
    if m=='resources/list':return {'resources':[resource]}
    if m=='resources/templates/list':return {'resourceTemplates':[]}
    if m=='resources/read' and a.get('uri')==uri:
        html=Path(__file__).with_name("panel.html").read_text(encoding="utf8")
        return dict(contents=[dict(uri=uri,mimeType=mime,text=html,_meta={'openai/ui':ui,'ui':{'prefersBorder':False}})])
    if m=='tools/call' and a.get('name') in ['usage_data','open_usage']:
        result={'content':[dict(type='text',text='Token 用量面板')]}
        if a['name']=='open_usage':
            from launch import start
            start(True)
        if a['name']=='usage_data':
            from usage import snapshot
            from live import live
            args=a.get('arguments') or {}
            mode=args.get('mode','summary')
            tid=args.get('thread') or None
            obj={} if mode=='live' else snapshot(mode=='all',{'fortnight':14,'month':30}.get(mode,7))
            try: obj['live']=live(tid)
            except Exception as ex: obj['live']={'note':'当前会话实时信息不可用 · '+type(ex).__name__}
            obj['version']=2
            result['_meta']={'usage':obj}
        return result
    if m=='ping':return {}
    raise KeyError(m)
if __name__=='__main__':
    for raw in sys.stdin:
        try:
            q=json.loads(raw)
            if 'id' not in q:continue
            out=dict(jsonrpc='2.0',id=q['id'])
            try:out['result']=handle(q['method'],q.get('params') or {})
            except KeyError:out['error']=dict(code=-32602,message='Unknown method or parameter')
            except Exception as e:
                traceback.print_exc(file=sys.stderr)
                out['error']=dict(code=-32603,message='Usage query failed: '+type(e).__name__)
            print(json.dumps(out,ensure_ascii=False,separators=(',',':')),flush=True)
        except (ValueError,TypeError):continue
