"""由网页控制的桌面采集服务，无独立 GUI。"""
import base64
import io
import json
from pathlib import Path
import threading
import time

from core import ChangeDetector, Store, DEFAULT_MENTION_NAMES, now
from workbench import Invalid

ROOT=Path(__file__).resolve().parent


class Desktop:
    def __init__(self):
        import desktop_io
        self.native=desktop_io
        self.lease=None

    def acquire(self):
        import ctypes
        from ctypes import wintypes
        kernel=ctypes.windll.kernel32
        kernel.CreateMutexW.argtypes=[ctypes.c_void_p,wintypes.BOOL,wintypes.LPCWSTR]
        kernel.CreateMutexW.restype=wintypes.HANDLE
        handle=kernel.CreateMutexW(None,False,'Local\\WeChatMaintenanceMonitor-'+str(ROOT).replace('\\','_'))
        if not handle:
            raise Invalid('无法取得采集器运行锁')
        if kernel.GetLastError()==183:
            kernel.CloseHandle.argtypes=[wintypes.HANDLE]
            kernel.CloseHandle(handle)
            raise Invalid('另一个采集器仍在运行，请先关闭旧的独立工具')
        self.lease=handle

    def release(self):
        if self.lease:
            import ctypes
            from ctypes import wintypes
            ctypes.windll.kernel32.CloseHandle.argtypes=[wintypes.HANDLE]
            ctypes.windll.kernel32.CloseHandle(self.lease)
            self.lease=None

    def pixels(self,rect): return self.native.icon_pixels(rect)
    def locked(self): return self.native.session_locked()
    def idle(self): return self.native.idle_seconds()
    def emergency(self): return self.native.emergency_stop()
    def capture(self): return self.native.bridge('capture')
    def check(self): return self.native.bridge('status')
    def screen(self): return self.native.ImageGrab.grab()


class Collector:
    def __init__(self,db_path,config_path=ROOT/'config.json',desktop=None,enabled=False):
        self.db_path=Path(db_path)
        self.config_path=Path(config_path)
        self.desktop=desktop
        self.enabled=enabled or desktop is not None
        self.config=json.loads(self.config_path.read_text(encoding='utf-8-sig'))
        self.baseline=None
        self.thread=None
        self.stop_event=threading.Event()
        self.operation=threading.Lock()
        self.lock=threading.RLock()
        self.info={'running':False,'capturing':False,'calibrated':False,'lastCheck':None,'lastSaved':0,'lastVisible':0,'error':'','message':'尚未启动监控'}

    def hardware(self):
        if not self.enabled:
            raise Invalid('测试环境禁止操作真实桌面')
        if self.desktop is None:
            self.desktop=Desktop()
        return self.desktop

    def update(self,**values):
        with self.lock:
            self.info.update(values)

    def status(self):
        with self.lock:
            return dict(self.info,groups=self.config['groups'],mentionNames=self.config.get('mention_names',list(DEFAULT_MENTION_NAMES)),iconRect=self.config.get('icon_rect'),pollSeconds=self.config['poll_seconds'])

    def inactive(self):
        if self.info['running'] or self.info['capturing']:
            raise Invalid('请先停止监控并等待当前读取结束')

    def save_config(self,body):
        with self.lock:
            self.inactive()
            groups=body.get('groups')
            if not isinstance(groups,list) or not 1<=len(groups)<=20 or any(not isinstance(g,str) or not g.strip() or len(g)>200 for g in groups):
                raise Invalid('请填写 1–20 个完整群名')
            updated=dict(self.config,groups=list(dict.fromkeys(g.strip() for g in groups)))
            # 提及筛选保持用户已确定的完整昵称，网页不提供绕开过滤的开关。
            updated['mention_names']=self.config.get('mention_names',list(DEFAULT_MENTION_NAMES))
            self.persist(updated)
        return self.status()

    def persist(self,config):
        temp=self.config_path.with_suffix('.tmp')
        temp.write_text(json.dumps(config,ensure_ascii=False,indent=2),encoding='utf-8')
        temp.replace(self.config_path)
        self.config=config

    def screen(self):
        with self.lock:
            self.inactive()
            image=self.hardware().screen()
            buffer=io.BytesIO()
            image.save(buffer,format='PNG')
            return {'image':'data:image/png;base64,'+base64.b64encode(buffer.getvalue()).decode('ascii'),'width':image.width,'height':image.height}

    def calibrate(self,rect=None):
        with self.lock:
            self.inactive()
            rect=rect if rect is not None else self.config.get('icon_rect')
            if not isinstance(rect,list) or len(rect)!=4 or any(type(n) is not int for n in rect):
                raise Invalid('请先框选托盘图标')
            screen=self.hardware().screen()
            x1,y1,x2,y2=rect
            if not (0<=x1<x2<=screen.width and 0<=y1<y2<=screen.height and 8<=x2-x1<=100 and 8<=y2-y1<=100):
                raise Invalid('请框选主屏内 8–100 像素大小的微信托盘图标')
            first=self.hardware().pixels(rect)
            time.sleep(.25)
            second=self.hardware().pixels(rect)
            if sum(abs(a-b) for a,b in zip(first,second))/max(1,len(first))>=self.config['change_threshold']:
                raise Invalid('图标正在变化，请先处理提醒，等外观稳定后重新校准')
            self.baseline=second
            self.persist(dict(self.config,icon_rect=rect))
            self.update(calibrated=True,error='',message='图标已校准，可以开始监控')
        return self.status()

    def check(self):
        return self.hardware().check()

    def capture(self,manual=True):
        if manual:
            with self.lock:
                self.inactive()
        if not self.operation.acquire(blocking=False):
            raise Invalid('正在读取消息，请等待完成')
        hw=None
        leased=False
        marked=False
        try:
            hw=self.hardware()
            if manual:
                with self.lock:
                    self.inactive()
                    hw.acquire()
                    leased=True
                    self.stop_event.clear()
                    self.update(capturing=True,error='',message='正在核对指定群并读取可见消息')
            else:
                self.update(capturing=True,message='正在核对指定群并读取可见消息')
            marked=True
            result=hw.capture()
            if self.stop_event.is_set():
                return self.status()
            visible=saved=0
            store=Store(self.db_path,mention_names=self.config.get('mention_names',DEFAULT_MENTION_NAMES))
            try:
                for capture in result['captures']:
                    if capture['group'] not in self.config['groups']:
                        continue
                    if capture.get('error'):
                        raise Invalid(capture['error'])
                    visible+=len(capture['messages'])
                    saved+=store.ingest(capture['group'],capture['messages'])
            finally:
                store.close()
            self.update(lastCheck=now(),lastVisible=visible,lastSaved=saved,error='',message=f'检查 {visible} 条可见内容，新增 {saved} 条符合 @ 规则的记录')
            return dict(self.status(),capturing=False)
        except Exception as error:
            self.update(error=str(error),message='本次读取失败')
            raise
        finally:
            if marked:
                self.update(capturing=False)
            if leased:
                hw.release()
            self.operation.release()

    def start(self):
        with self.lock:
            self.inactive()
            if self.baseline is None:
                raise Invalid('请先在没有提醒时校准托盘图标')
            hw=self.hardware()
            hw.acquire()
            self.stop_event.clear()
            self.update(running=True,error='',message='监控中，先检查一次现有可见消息，再等待图标变化')
            self.thread=threading.Thread(target=self.run,daemon=True,name='wechat-collector')
            self.thread.start()
        return self.status()

    def run(self):
        hw=self.hardware()
        detector=ChangeDetector(self.baseline,self.config['change_threshold'])
        initial=True
        last=-float('inf')
        try:
            while not self.stop_event.wait(self.config['poll_seconds']):
                if hw.emergency():
                    self.stop_event.set()
                    break
                if hw.locked():
                    continue
                changed,_=detector.feed(hw.pixels(self.config['icon_rect']))
                if not initial and (not changed or time.monotonic()-last<self.config['cooldown_seconds']):
                    continue
                if hw.idle()<self.config['idle_seconds']:
                    continue
                self.capture(manual=False)
                initial=False
                last=time.monotonic()
                if self.stop_event.wait(.5):
                    break
                detector=ChangeDetector(hw.pixels(self.config['icon_rect']),self.config['change_threshold'])
        except Exception as error:
            self.update(error=str(error))
        finally:
            hw.release()
            self.update(running=False,capturing=False,message='监控已停止')

    def stop(self,wait=False):
        self.stop_event.set()
        self.update(message='已请求停止，等待当前读取结束' if self.info['capturing'] else '监控已停止')
        if wait and self.thread:
            self.thread.join(timeout=30)
        return self.status()
