import threading, hashlib, json, time
from usage import snapshot, root
from live import live
from desktop_activity import voice_activity, background_activity
_lock=threading.Lock()
def query(mode='summary',thread=None,revision=None):
    with _lock:
        info={} if mode=='live' else snapshot(mode=='all',{'fortnight':14,'month':30}.get(mode,7))
        if mode!='live':
            cutoff=0 if info['all'] else int(time.time())-info['days']*86400
            voice=voice_activity(root,cutoff)
            if voice is not None:
                info['skydive']=voice
            info['background']=background_activity(cutoff)
            # A signature over the actual visible data also detects metadata edits
            # and rolling cutoff changes, not just appended logs.
            sig=hashlib.blake2s(json.dumps(info,ensure_ascii=False,separators=(',',':')).encode(),digest_size=16).hexdigest()
            if sig==revision:info={'unchanged':True}
            info['revision']=sig
        info.update(version=2,live=live(thread or None))
        return info
