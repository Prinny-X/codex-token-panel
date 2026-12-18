"""Local Codex meter. All windows belong to this process."""
import ctypes as ct
import json
from theme import Theme
import os
import re
import sys
import time
os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS","--disable-gpu")
os.environ.setdefault("QT_OPENGL","software")
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import win32api
import win32con as wc
import win32event
import win32gui as wg
import win32process
from PySide6.QtCore import QObject, QEvent, QFile, QTimer, QUrl, Signal, Slot, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QFont
from PySide6.QtWidgets import QApplication, QWidget, QMenu
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWebEngineCore import (QWebEngineProfile, QWebEnginePage, QWebEngineScript,
                                    QWebEngineSettings, QWebEngineUrlRequestInterceptor)

ROOT = Path(__file__).resolve().parent
PANEL = QUrl.fromLocalFile(str(ROOT / 'panel.html'))
FLAGS = Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
kernel = ct.WinDLL('kernel32', use_last_error=True)
image_name = kernel.QueryFullProcessImageNameW
image_name.argtypes = [ct.c_void_p, ct.c_uint, ct.c_wchar_p, ct.POINTER(ct.c_uint)]


def codex_handle(hwnd):
    if not hwnd or wg.GetClassName(hwnd) != 'Chrome_WidgetWin_1':
        return None
    pid = win32process.GetWindowThreadProcessId(hwnd)[1]
    handle = win32api.OpenProcess(0x1000 | wc.SYNCHRONIZE, False, pid)
    buf = ct.create_unicode_buffer(32768)
    n = ct.c_uint(len(buf))
    if image_name(int(handle), 0, buf, ct.byref(n)) and re.search(
            r'\\WindowsApps\\OpenAI\.Codex_[^\\]+\\app\\ChatGPT\.exe$', buf.value, re.I):
        return handle
    return None


class Meter(QObject):
    reply = Signal(str)

    def __init__(self, owner):
        super().__init__(owner)
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.storage_pool = ThreadPoolExecutor(max_workers=1)
        self.storage=None
        self.price_pool=ThreadPoolExecutor(max_workers=1)

    @Slot(int,bool)
    def priceRequest(self,request_id,update):
        self.price_pool.submit(self.priceFetch,request_id,update)

    def priceFetch(self,request_id,update):
        try:
            from official_rates import read_prices
            data=read_prices(update)
        except Exception:
            data={'error':'价格更新失败，已保留原价。'}
        try:self.reply.emit(json.dumps({'id':request_id,'data':data}))
        except RuntimeError:pass

    @Slot(str)
    def storageRequest(self,raw):
        if len(raw)<=8*1024*1024:self.storage_pool.submit(self.storageFetch,raw)

    def storageFetch(self,raw):
        out={'id':None}
        try:
            msg=json.loads(raw)
            out['id']=msg['id']
            if self.storage is None:
                from disk_actions import Storage
                self.storage=Storage()
            out['data']=self.storage.run(msg)
        except Exception as exc:
            out['error']='存储操作未完成，请重新扫描 · '+type(exc).__name__
        try:self.reply.emit(json.dumps(out,ensure_ascii=True,separators=(',',':')))
        except RuntimeError:pass

    @Slot(str)
    def request(self, raw):
        if len(raw) <= 1024:
            self.pool.submit(self.fetch, raw)

    def fetch(self, raw):
        result = {'id': None}
        try:
            msg = json.loads(raw)
            result['id'] = msg['id']
            mode = msg.get('mode', 'summary')
            tid = msg.get('thread') or None
            if mode not in ('summary', 'live', 'all', 'fortnight', 'month') or (tid and not re.fullmatch('[a-zA-Z0-9_-]{1,80}', tid)):
                raise ValueError()
            from backend import query
            result['data'] = query(mode, tid, msg.get('revision'))
            payload = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        except Exception as exc:
            payload = json.dumps({'id': result['id'], 'error': '读取本地用量失败 · ' + type(exc).__name__})
        try:
            self.reply.emit(payload)
        except RuntimeError:
            pass  # Popup destroyed during shutdown.


class LocalOnly(QWebEngineUrlRequestInterceptor):
    def interceptRequest(self, info):
        u = info.requestUrl()
        if u != PANEL and u.scheme() not in ('blob', 'data', 'about'):
            info.block(True)


class Page(QWebEnginePage):
    def acceptNavigationRequest(self, url, kind, main):
        return main and url == PANEL

    def createWindow(self, kind):
        return None


class Dashboard(QWebEngineView):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowFlags(FLAGS)
        self.setWindowTitle('Token 用量')
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self.profile_ = QWebEngineProfile('CodexMeter',self)
        self.profile_.setPersistentStoragePath(str(ROOT / 'preferences'))
        self.profile_.setHttpCacheType(QWebEngineProfile.HttpCacheType.NoCache)
        self.blocker = LocalOnly(self)
        self.profile_.setUrlRequestInterceptor(self.blocker)
        self.profile_.downloadRequested.connect(lambda item: item.cancel())
        page = Page(self.profile_, self)
        self.setPage(page)
        page.setBackgroundColor(QColor(parent.theme.colors['bg']))
        self.loadFinished.connect(lambda ok: self.apply_theme(parent.theme.colors) if ok else None)
        attr = QWebEngineSettings.WebAttribute
        for option in (attr.LocalContentCanAccessRemoteUrls, attr.LocalContentCanAccessFileUrls,
                       attr.JavascriptCanOpenWindows, attr.JavascriptCanPaste, attr.NavigateOnDropEnabled,
                       attr.DnsPrefetchEnabled, attr.HyperlinkAuditingEnabled):
            page.settings().setAttribute(option, False)
        page.settings().setAttribute(attr.JavascriptCanAccessClipboard, True)
        page.settings().setAttribute(attr.LocalStorageEnabled, True)
        self.channel = QWebChannel(page)
        self.meter = Meter(self.channel)
        self.channel.registerObject('meter', self.meter)
        page.setWebChannel(self.channel)
        js = QFile(':/qtwebchannel/qwebchannel.js')
        if not js.open(QFile.OpenModeFlag.ReadOnly):
            raise RuntimeError('Missing qwebchannel.js')
        script = QWebEngineScript()
        script.setName('Local meter bridge')
        script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld.value)
        script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
        script.setSourceCode(bytes(js.readAll()).decode('utf8'))
        page.scripts().insert(script)
        self.load(PANEL)

    def apply_theme(self, colors):
        self.page().setBackgroundColor(QColor(colors['bg']))
        self.page().runJavaScript("""(p=>{
            const root=document.documentElement;
            if(!root)return;
            for(const [k,v] of Object.entries(p))root.style.setProperty('--tp-'+k,v);
            root.style.colorScheme=p.scheme;
        })("""+json.dumps(colors)+")")

class Badge(QWidget):
    def __init__(self):
        super().__init__(None, FLAGS | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.resize(116, 24)
        self.host = 0
        self.process = None
        self.panel = None
        self.first_open = '--show' in sys.argv
        self.in_menu = False
        self.anchor = None
        self.theme = Theme(self)
        self.timeout = time.monotonic() + 120
        self.popup_time = 0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.track)
        self.timer.start(80)
        QApplication.instance().installEventFilter(self)
        self.track()
        # Construct Chromium once, after the desktop launch has settled.
        QTimer.singleShot(2400,self.preload)

    def preload(self):
        if self.panel is None:
            self.panel=Dashboard(self)
            self.panel.resize(460,740)

    def eventFilter(self, obj, ev):
        if (ev.type() == QEvent.Type.KeyPress and ev.key() == Qt.Key.Key_Escape
                and self.panel and self.panel.isVisible() and not self.in_menu):
            self.panel.page().runJavaScript("window.cancelStorage?.()")
            self.collapse()
            return True
        return False

    def collapse(self):
        if self.panel and self.panel.isVisible():
            self.panel.page().runJavaScript("window.cancelStorage?.()")
            self.panel.hide()
            self.update()

    def track(self):
        try:
            self.sync()
        except (wg.error, OSError):
            self.collapse()
            self.hide()

    def sync(self):
        now = time.monotonic()
        if self.process:
            if win32event.WaitForSingleObject(self.process, 0) == wc.WAIT_OBJECT_0:
                QApplication.quit()
                return
        elif now > self.timeout:
            QApplication.quit()
            return
        if self.in_menu:
            return
        if win32event.WaitForSingleObject(show_event,0)==wc.WAIT_OBJECT_0:
            self.first_open=True
            self.anchor=None
        fg = wg.GetForegroundWindow()
        opened = self.panel and self.panel.isVisible()
        in_panel = opened and (fg == int(self.panel.winId()) or
                               (fg and win32process.GetWindowThreadProcessId(fg)[1] == os.getpid()))
        if not in_panel and fg != self.host:
            if opened and now-self.popup_time < 0.25:
                return
            self.collapse()
            self.hide()
            if self.timer.interval() != 200:
                self.timer.setInterval(200)
            if not fg or not wg.IsWindowVisible(fg) or wg.IsIconic(fg):
                return
            handle = codex_handle(fg)
            if not handle:
                return
            self.host, self.process = fg, handle
            self.anchor = None
        elif not in_panel and opened and now-self.popup_time >= 0.25:
            self.collapse()
        if not self.host or not wg.IsWindowVisible(self.host) or wg.IsIconic(self.host):
            self.collapse()
            self.hide()
            return
        if self.timer.interval() != 45:
            self.timer.setInterval(45)
        _, _, width, height = wg.GetClientRect(self.host)
        x, y = wg.ClientToScreen(self.host, (0, 0))
        scale = (ct.windll.user32.GetDpiForWindow(self.host) or 96)/96
        if width < 570*scale or height < 135*scale:
            self.collapse()
            self.hide()
            return
        anchor = (x, y, width, height, scale)
        if self.anchor != anchor or not self.isVisible():
            self.anchor = anchor
            self.show()
            self.position(self, x+round(310*scale), y+round(6*scale), round(116*scale), round(24*scale))
            if self.first_open:
                self.first_open=False
                QTimer.singleShot(160,self.first_popup)
            if self.panel and self.panel.isVisible():
                self.place_panel()
    @staticmethod
    def position(widget, x, y, w, h):
        wg.SetWindowPos(int(widget.winId()), wc.HWND_TOPMOST, x, y, w, h, wc.SWP_NOACTIVATE)

    def place_panel(self):
        x,y,width,height,s = self.anchor
        monitor=win32api.MonitorFromWindow(self.host,wc.MONITOR_DEFAULTTONEAREST)
        l,t,r,b=win32api.GetMonitorInfo(monitor)['Work']
        w=min(round(460*s),width-16,r-l)
        h=min(round(740*s),height-round(48*s),b-t)
        left=max(l,min(x+round(310*s),x+width-w-8,r-w))
        top=max(t,min(y+round(36*s),b-h))
        self.position(self.panel,left,top,w,h)

    def first_popup(self):
        if self.isVisible() and wg.GetForegroundWindow()==self.host and (not self.panel or not self.panel.isVisible()):
            self.toggle()

    def mousePressEvent(self, ev):
        if ev.button()==Qt.MouseButton.RightButton:
            self.collapse()
            self.in_menu=True
            try:
                menu=QMenu(self)
                c=self.theme.colors
                menu.setStyleSheet("QMenu{background:%s;color:%s;border:1px solid %s;padding:4px} QMenu::item:selected{background:%s}"%(c['card'],c['ink'],c['border'],c['selected']))
                action=menu.addAction('退出 Token 用量')
                if menu.exec(ev.globalPosition().toPoint())==action:
                    (ROOT/'paused').write_text(str(win32process.GetWindowThreadProcessId(self.host)[1]))
                    QApplication.quit()
                menu.deleteLater()
            finally:
                self.in_menu=False
            return
        if ev.button()!=Qt.MouseButton.LeftButton:
            return
        self.toggle()

    def toggle(self):
        if self.panel and self.panel.isVisible():
            self.collapse()
            return
        if not self.panel:
            self.panel=Dashboard(self)
        else:
            self.panel.page().runJavaScript("window.openMeter?.()")
        self.popup_time=time.monotonic()
        self.panel.resize(460,740)
        self.panel.show()
        self.place_panel()
        self.panel.raise_()
        self.panel.activateWindow()
        self.panel.setFocus()
        self.update()

    def enterEvent(self, event):
        self.update()

    def leaveEvent(self, event):
        self.update()

    def paintEvent(self, event):
        p=QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        active=self.underMouse() or (self.panel and self.panel.isVisible())
        c=self.theme.colors
        bg=c['navy' if active else 'glow']
        p.setBrush(QColor(bg))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(self.rect(),8,8)
        p.setPen(QPen(QColor('#94f6dc'),2.5,Qt.PenStyle.SolidLine,Qt.PenCapStyle.RoundCap))
        for i,v in enumerate((5,11,8)):
            p.drawLine(12+i*5,17,12+i*5,17-v)
        p.setPen(QColor('#ffffff'))
        font=QFont('Microsoft YaHei UI')
        font.setPixelSize(12)
        font.setWeight(QFont.Weight.Medium)
        p.setFont(font)
        p.drawText(28,0,70,24,Qt.AlignmentFlag.AlignCenter,'Token 用量')
        p.setPen(QPen(QColor('#dce6ff'),1.3))
        p.drawLine(101,14 if active else 11,104,11 if active else 14)
        p.drawLine(104,11 if active else 14,107,14 if active else 11)
        p.end()


if __name__=='__main__':
    mutex=win32event.CreateMutex(None,False,r'Local\CodexUsagePanelOverlay')
    if win32api.GetLastError()==183:
        sys.exit(0)
    show_event=win32event.CreateEvent(None,False,False,r'Local\CodexUsagePanelShow')
    app=QApplication(sys.argv)
    app.setApplicationName('Codex Token 用量')
    app.setQuitOnLastWindowClosed(False)
    badge=Badge()
    sys.exit(app.exec())
