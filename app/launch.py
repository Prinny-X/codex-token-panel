"""Only show the companion for an active Codex desktop process."""
from pathlib import Path
import sys,os,subprocess,ctypes as ct
import win32gui, win32api, win32event, win32process
def start(show=False):
    if sys.platform!='win32':return
    try:
        h=win32event.OpenMutex(0x100000,False,r'Local\CodexUsagePanelOverlay')
        h.Close()
        if show:
            try:
                evt=win32event.OpenEvent(2,False,r'Local\CodexUsagePanelShow')
                win32event.SetEvent(evt)
            except win32api.error:pass
        return
    except win32api.error:pass
    owners=[]
    def check_process(pid):
        try:
            proc=win32api.OpenProcess(0x1000,False,pid)
            buf=ct.create_unicode_buffer(32768)
            n=ct.c_uint(len(buf))
            if ct.windll.kernel32.QueryFullProcessImageNameW(ct.c_void_p(int(proc)),0,buf,ct.byref(n)):
                f=Path(buf.value)
                if f.name.lower()=='chatgpt.exe' and f.parent.parent.name.lower().startswith('openai.codex_'):
                    owners.append(pid)
        except win32api.error:pass
    def check(hwnd,_):
        if win32gui.IsWindowVisible(hwnd) and win32gui.GetClassName(hwnd)=='Chrome_WidgetWin_1':
            check_process(win32process.GetWindowThreadProcessId(hwnd)[1])
    win32gui.EnumWindows(check,None)
    # The desktop process may initialize MCP before its first visible window.
    # The overlay already waits for a foreground Codex window for up to 120s.
    if not owners:
        for pid in win32process.EnumProcesses():
            if pid:
                check_process(pid)
    if not owners:
        if show:
            raise SystemExit('Open Codex for Windows (Microsoft Store) first, then run Start.cmd again.')
        return
    path=Path(__file__).resolve().parent
    flag=path/'paused'
    if flag.exists() and flag.read_text().strip() in {str(pid) for pid in owners} and not show:return
    if flag.exists():flag.write_text('')
    subprocess.Popen([str(Path(sys.executable).with_name('pythonw.exe')),'-B',str(path/'overlay.py')]+(['--show'] if show else []),cwd=path,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,close_fds=True)
if __name__=='__main__':start(True)
