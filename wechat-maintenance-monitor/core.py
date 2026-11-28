"""纯本地存储、保守的可见消息去重和提醒检测。"""
import csv
import hashlib
import json
import re
import sqlite3
import unicodedata
from collections import deque
from datetime import datetime, timezone

DEFAULT_MENTION_NAMES = ('示例维修组  技术员甲101（净化）', '示例维修组-_-技术员乙')


def now():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def mentions_target(raw, names):
    """根据可见 @ 文字匹配任一完整称呼，不把普通名字或发言人当作 @。"""
    if not names:
        return True
    # 显示空格可能为 U+2005；全角 @、括号及连续空白统一比较，原文不修改。
    def normalized(value):
        value = unicodedata.normalize('NFKC', value)
        value = re.sub(r'[\s\u200b\ufeff]+', ' ', value).strip()
        # 界面显示或转写可能在括号前、括号内多一个空格；保留闭括号后的提及边界。
        value = re.sub(r' *\( *', '(', value)
        return re.sub(r' *\)', ')', value)
    alternatives = '|'.join(re.escape(normalized(name)) for name in names)
    return bool(re.search(r'(?<![A-Za-z0-9_@])@ *(?:' + alternatives + r')(?=$|[\s@，。！？、：；,.!?:;（）()\[\]【】])', normalized(raw)))


def fingerprint(kind, raw):
    return (kind, hashlib.sha256(raw.encode('utf-8')).hexdigest())


def hint(raw):
    """只给检索标签，不猜负责人、日期，也不把反馈认定为已完工。"""
    if any(word in raw for word in ("修好了", "已修复", "已完成", "恢复正常", "维修完成")):
        return "疑似完工反馈（待确认）"
    if any(word in raw for word in ("正在处理", "已到现场", "处理中", "安排维修")):
        return "疑似处理进度（待确认）"
    if any(word in raw for word in ("故障", "报修", "漏水", "不制冷", "报警", "坏了", "维修", "异常")):
        return "疑似报修（待确认）"
    return "其他群消息"


def appended(previous, current):
    """后缀/前缀对齐；没有可靠重叠时保存整屏并标为待核对。"""
    if previous == current:
        return [], "相同可见内容"
    if not previous:
        return current, "首次采集：可见历史，非新消息时间"
    for n in range(min(len(previous), len(current)), 0, -1):
        if previous[-n:] == current[:n]:
            return current[n:], "与上次可见内容重叠"
    # 向上滚动或短暂布局变化露出旧片段，避免再次追加。
    for i in range(len(previous) - len(current) + 1):
        if previous[i:i + len(current)] == current:
            return [], "上次可见内容的片段"
    return current, "无可见重叠：可能重复或漏读，需核对"


class ChangeDetector:
    def __init__(self, baseline, threshold=12, confirmations=2):
        self.baseline = tuple(baseline)
        self.threshold = threshold
        self.confirmations = confirmations
        self.recent = deque(maxlen=6)

    def feed(self, pixels):
        pixels = tuple(pixels)
        if len(pixels) != len(self.baseline) or not pixels:
            raise ValueError("图标采样尺寸发生变化，请重新校准")
        score = sum(abs(a-b) for a, b in zip(pixels, self.baseline)) / len(pixels)
        # 闪烁会在正常帧和变化帧间交替，不能要求变化帧连续出现。
        self.recent.append(score >= self.threshold)
        return sum(self.recent) >= self.confirmations, score


def safe_cell(value):
    text = str(value or "")
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


class Store:
    def __init__(self, path, mention_names=()):
        self.mention_names = tuple(mention_names)
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS snapshots (
                group_name TEXT PRIMARY KEY, contents TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS captures (
                id INTEGER PRIMARY KEY, observed_at TEXT NOT NULL,
                group_name TEXT NOT NULL, alignment TEXT NOT NULL, count INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY, capture_id INTEGER NOT NULL,
                observed_at TEXT NOT NULL, group_name TEXT NOT NULL,
                raw TEXT NOT NULL, kind TEXT NOT NULL, hint TEXT NOT NULL,
                alignment TEXT NOT NULL, review TEXT NOT NULL DEFAULT '待核对', note TEXT NOT NULL DEFAULT '');
            CREATE TABLE IF NOT EXISTS capture_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        """)
        with self.db:
            if not self.db.execute("SELECT 1 FROM capture_meta WHERE key='fingerprints_v1'").fetchone():
                for group, contents in self.db.execute('SELECT group_name,contents FROM snapshots').fetchall():
                    encoded = [fingerprint(kind, raw) for kind, raw in json.loads(contents)]
                    self.db.execute('UPDATE snapshots SET contents=? WHERE group_name=?',(json.dumps(encoded),group))
                self.db.execute("INSERT INTO capture_meta VALUES('fingerprints_v1','1')")
            # 清理旧消息之后也不复用编号，保留来源引用的稳定性。
            maximum = self.db.execute('SELECT COALESCE(MAX(id),0) FROM messages').fetchone()[0]
            self.db.execute("INSERT INTO capture_meta VALUES('last_message_id',?) ON CONFLICT(key) DO UPDATE SET value=MAX(CAST(value AS INTEGER),CAST(excluded.value AS INTEGER))",(maximum,))

    def ingest(self, group, messages):
        if not messages:
            return 0
        current = [fingerprint(m['kind'], m['raw']) for m in messages]
        row = self.db.execute("SELECT contents FROM snapshots WHERE group_name=?", (group,)).fetchone()
        previous = [tuple(x) for x in json.loads(row[0])] if row else []
        additions, alignment = appended(previous, current)
        candidates = messages[-len(additions):] if additions else []
        accepted = [m for m in candidates if mentions_target(m['raw'], self.mention_names)]
        observed = now()
        with self.db:
            capture_id = self.db.execute("INSERT INTO captures(observed_at,group_name,alignment,count) VALUES(?,?,?,?)",
                                         (observed, group, alignment, len(accepted))).lastrowid
            last_id = int(self.db.execute("SELECT value FROM capture_meta WHERE key='last_message_id'").fetchone()[0])
            for message in accepted:
                kind, raw = message['kind'], message['raw']
                last_id += 1
                self.db.execute("INSERT INTO messages(id,capture_id,observed_at,group_name,raw,kind,hint,alignment) VALUES(?,?,?,?,?,?,?,?)",
                                (last_id, capture_id, observed, group, raw, kind, hint(raw), alignment))
            self.db.execute("UPDATE capture_meta SET value=? WHERE key='last_message_id'",(last_id,))
            self.db.execute("INSERT OR REPLACE INTO snapshots VALUES(?,?)", (group, json.dumps(current, ensure_ascii=False)))
        return len(accepted)

    def rows(self, search="", limit=1000):
        self.db.row_factory = sqlite3.Row
        escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        return self.db.execute("SELECT * FROM messages WHERE raw LIKE ? ESCAPE '\\' OR note LIKE ? ESCAPE '\\' ORDER BY id DESC LIMIT ?",
                               (f"%{escaped}%", f"%{escaped}%", limit)).fetchall()

    def review(self, message_id, state, note):
        if state not in ("待核对", "已核对", "已忽略"):
            raise ValueError("核对状态无效")
        with self.db:
            self.db.execute("UPDATE messages SET review=?,note=? WHERE id=?", (state, note, message_id))

    def export(self, path):
        with open(path, "w", encoding="utf-8-sig", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(["编号", "采集时间（非消息发送时间）", "群名", "原文", "消息控件类型", "关键词提示", "去重依据", "核对状态", "人工备注"])
            for row in self.db.execute("SELECT id,observed_at,group_name,raw,kind,hint,alignment,review,note FROM messages ORDER BY id"):
                writer.writerow([safe_cell(cell) for cell in row])

    def close(self):
        self.db.close()
