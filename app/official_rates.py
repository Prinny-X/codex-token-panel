"""Public OpenAI price sheet. No account data, prompts or local model list leave this machine."""
import json, os, re, urllib.request
from pathlib import Path
from decimal import Decimal
from datetime import datetime
URL='https://developers.openai.com/api/docs/pricing.md'
LIMIT=2*1024*1024

def selectable():
    home=Path(os.environ.get('CODEX_HOME') or Path.home()/'.codex')
    catalog=json.loads((home/'models_cache.json').read_text('utf-8-sig'))
    models=list(dict.fromkeys(m['slug'] for m in catalog['models']
        if m.get('visibility')=='list' and re.fullmatch(r'[a-zA-Z0-9][\w.-]{0,127}',m.get('slug',''))))
    if not models:raise ValueError('empty list')
    return models

def parse(md,models):
    if 'Prices per 1M tokens' not in md:raise ValueError('units')
    text=md.split('### Standard pricing data',1)[-1]
    if text==md:raise ValueError('missing Standard section')
    text=re.split(r'(?m)^#{1,3}\s+',text,maxsplit=1)[0]
    result={}
    columns=None
    for line in text.splitlines():
        line=line.strip()
        if not line.startswith('|'):
            columns=None
            continue
        row=[cell.strip().strip('~\x60') for cell in line.strip('|').split('|')]
        if row[0].lower()=='model':
            heads=[v.lower() for v in row]
            columns=None
            for prefix in ('short context ',''):
                keys=[prefix+x for x in ('input','cached input','output')]
                if all(heads.count(k)==1 for k in keys):
                    columns=[heads.index(k) for k in keys]
                    break
            continue
        if not columns or row[0] not in models or len(row)<=max(columns):continue
        fields=[row[i] for i in columns]
        if not all(re.fullmatch(r'\$\d{1,6}(?:\.\d{1,10})?',v) for v in fields):continue
        values=[float(Decimal(v[1:])) for v in fields]
        if not (0<=values[1]<=values[0] and values[0]>0 and values[2]>0):continue
        if row[0] in result and result[row[0]]!=values:raise ValueError('ambiguous')
        result[row[0]]=values
    if not result:raise ValueError('no matching rows')
    return result

class FixedOrigin(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kw):return None

def read_prices(update):
    try:models=selectable()
    except (OSError,KeyError,ValueError,TypeError,AttributeError):
        return {'error':'无法读取 Codex 可选模型目录，原价已保留。请在 Codex 中打开模型选择器后重试。'}
    if not update:return {'models':models}
    try:
        req=urllib.request.Request(URL,headers={'Accept':'text/markdown','Cache-Control':'no-cache'})
        with urllib.request.build_opener(FixedOrigin()).open(req,timeout=12) as page:
            raw=page.read(LIMIT+1)
            if page.status!=200 or len(raw)>LIMIT:raise OSError()
    except (OSError,TimeoutError):
        return {'error':'无法连接 OpenAI 价格页，请检查网络后重试。原价已保留。'}
    try:prices=parse(raw.decode('utf-8-sig'),models)
    except (ValueError,IndexError):
        return {'error':'官网价表格式已变或没有匹配模型，未改动原价。'}
    return dict(models=models,prices=prices,at=datetime.now().strftime('%Y-%m-%d %H:%M'))
