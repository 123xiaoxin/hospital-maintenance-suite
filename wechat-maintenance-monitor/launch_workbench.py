"""启动本机服务后打开浏览器；不随系统启动。"""
import ctypes
import json
from pathlib import Path
import subprocess
import sys
import time
from urllib.request import urlopen
import webbrowser

ROOT = Path(__file__).resolve().parent
URL = 'http://127.0.0.1:8766'


def ready():
    try:
        with urlopen(URL+'/api/health',timeout=1) as response:
            data = json.load(response)
        if data.get('application') != 'wechat-maintenance-workbench':
            raise RuntimeError('8766 端口正在被其他程序占用')
        return True
    except OSError:
        return False


def main():
    if not ready():
        with (ROOT/'server.log').open('a',encoding='utf-8') as log:
            process = subprocess.Popen([sys.executable,str(ROOT/'server.py')],cwd=ROOT,stdout=log,stderr=log,creationflags=subprocess.CREATE_NO_WINDOW)
        for _ in range(40):
            time.sleep(0.25)
            if ready():
                break
            if process.poll() is not None:
                raise RuntimeError('本地服务启动失败，请查看同目录 server.log')
        else:
            raise RuntimeError('本地服务未就绪，请查看 server.log')
    webbrowser.open(URL)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        ctypes.windll.user32.MessageBoxW(None,str(error),'维保工作台启动失败',0x10)
