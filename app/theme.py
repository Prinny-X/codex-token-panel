import json, os, re, tomllib
from pathlib import Path
from PySide6.QtCore import QObject, QFileSystemWatcher, QTimer
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt

ROOT = Path(__file__).resolve().parent
CONFIG = Path(os.getenv('CODEX_HOME') or Path.home()/'.codex')/'config.toml'
PRESETS = json.loads((ROOT/'codex_palettes.json').read_text('utf8'))

def rgb(c):
    return tuple(bytes.fromhex(c[1:]))

def mix(a,b,t):
    return '#'+bytes(round(x*(1-t)+y*t) for x,y in zip(rgb(a),rgb(b))).hex()

def lum(c):
    return .05+sum(w*(v/3294.6 if v<=10 else ((v/255+.055)/1.055)**2.4)
                   for v,w in zip(rgb(c),(.2126,.7152,.0722)))

def ratio(a,b):
    return max(lum(a),lum(b))/min(lum(a),lum(b))

def palette(d,system_dark):
    mode=d.get('appearanceTheme','system')
    if mode not in ('dark','light'):
        mode='dark' if system_dark else 'light'
    dark=mode=='dark'
    key='appearance'+mode.title()
    preset=PRESETS.get(d.get(key+'CodeThemeId','codex'),{}).get(mode,{})
    t=d.get(key+'ChromeTheme',preset)
    def color(k,default,src=t):
        c=src.get(k)
        return c if isinstance(c,str) and re.fullmatch('#[0-9a-fA-F]{6}',c) else default
    bg=color('surface','#181818' if dark else '#ffffff')
    ink=color('ink','#ffffff' if dark else '#1a1c1f')
    if ratio(bg,ink)<4.5:
        ink=max(('#ffffff','#000000'),key=lambda v:ratio(v,bg))
    accent=color('accent','#339cff')
    sem=t.get('semanticColors',{})
    added=color('diffAdded','#40c977' if dark else '#00a240',sem)
    removed=color('diffRemoved','#fa423e' if dark else '#ba2623',sem)
    skill=color('skill','#ad7bf9' if dark else '#924ff7',sem)
    gain=.65+min(100,max(0,t.get('contrast',60 if dark else 45)))*.007
    def tone(n):return mix(bg,ink,n*gain)
    p=dict(bg=bg,ink=ink,accent=accent,card=tone(.045),control=tone(.08),hover=tone(.12),
           border=tone(.18),selected=mix(bg,accent,.16),positive=mix(bg,added,.11),
           green=added,red=removed,purple=skill,orange='#ed9722',cyan='#21b7cf',lime='#95b635')
    def readable(c,base):
        for i in range(21):
            value=mix(c,ink,i/20)
            if ratio(value,base)>=4.5:return value
        return ink
    p.update(muted=readable(tone(.66),p['control']),link=readable(accent,p['selected']),
             success=readable(added,p['positive']),warning=readable('#ffad49',p['card']),
             icon=readable(accent,p['control']),scheme=mode,channels=','.join(map(str,rgb(accent))))
    # Separate surface, ink and controls even with highly saturated user themes.
    def blend_to(c,base,target):
        for n in range(21):
            v=mix(c,target,n/20)
            if ratio(v,base)>=4.7:return v
        return target
    glow=blend_to(mix(accent,'#5250dc',.24),'#ffffff','#101532')
    paper=mix(bg,ink,.055) if dark else bg
    if ratio(ink,paper)<4.7:ink=max(('#ffffff','#000000'),key=lambda v:ratio(v,paper))
    navy=mix('#111b35',glow,.16)
    brand=blend_to(accent,paper,ink)
    p.update(brand=brand,fg='#101627' if lum(brand)>.23 else '#ffffff',
        canvas=mix(bg,glow,.09) if not dark else mix(bg,'#030715',.44),
        paper=paper,line=mix(paper,ink,.15),navy=navy,glow=glow,
        sub=blend_to(mix(paper,ink,.64),paper,ink),tint=mix(paper,brand,.105),
        main=ink,linktext=blend_to(brand,mix(paper,brand,.105),ink))
    return p

class Theme(QObject):
    def __init__(self,owner):
        super().__init__(owner)
        self.owner=owner
        self.watch=QFileSystemWatcher([str(CONFIG.parent)],self)
        self.delay=QTimer(self,singleShot=True,interval=100)
        self.delay.timeout.connect(self.refresh)
        self.watch.fileChanged.connect(lambda _:self.delay.start())
        self.watch.directoryChanged.connect(self.changed)
        QApplication.styleHints().colorSchemeChanged.connect(lambda _:self.refresh())
        self.stamp=None
        self.refresh()

    def changed(self,*args):
        try:
            st=CONFIG.stat()
            if (st.st_mtime_ns,st.st_ino)!=self.stamp or not self.watch.files():
                self.delay.start()
        except OSError:pass

    def refresh(self):
        try:
            st=CONFIG.stat()
            if not self.watch.files():self.watch.addPath(str(CONFIG))
            d=tomllib.loads(CONFIG.read_text('utf-8-sig')).get('desktop',{})
            self.stamp=(st.st_mtime_ns,st.st_ino)
        except (OSError,ValueError):
            if hasattr(self,'colors'):return
            d={}
        self.colors=palette(d,QApplication.styleHints().colorScheme()==Qt.ColorScheme.Dark)
        self.owner.update()
        if self.owner.panel:self.owner.panel.apply_theme(self.colors)
