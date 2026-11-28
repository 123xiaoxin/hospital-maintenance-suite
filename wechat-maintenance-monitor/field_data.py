"""现场设备数据：与工单共用设备台账，CSV 整批验证后事务写入。"""
import csv
import io
import json
import math
from datetime import datetime,timezone,timedelta
from uuid import uuid4

from core import now
from workbench import Invalid,require,text,validate


def stamp(value):
    try:
        parsed=datetime.fromisoformat(value.replace('Z','+00:00'))
        require(parsed.tzinfo is not None and 'T' in value,'时间必须带时区')
        return parsed.astimezone(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
    except (ValueError,AttributeError):
        raise Invalid('测量时间无效，需带时区的 ISO 时间') from None


def insert_samples(store,rows,code_map):
    require(isinstance(rows,list) and len(rows)<=100000,'测量记录过多')
    units={(r[0],r[1]):r[2] for r in store.db.execute('SELECT DISTINCT device_id,point,unit FROM measurements')}
    inserted=skipped=0
    for index,row in enumerate(rows,2):
        require(isinstance(row,dict),'测量记录格式无效')
        code=row.get('deviceId','')
        require(code in code_map,f'第 {index} 行：设备编号不存在或不唯一')
        identifier=code_map[code]
        timestamp=stamp(row.get('timestamp',''))
        point=text(row.get('point',''),'点位',True,80)
        unit=text(row.get('unit',''),'单位',True,20)
        try:
            value=float(row.get('value',''))
        except (ValueError,TypeError):
            raise Invalid(f'第 {index} 行：数值无效') from None
        require(math.isfinite(value),'数值必须有限')
        key=(identifier,point)
        require(key not in units or units[key]==unit,'同一设备点位必须保持单位一致')
        units[key]=unit
        changed=store.db.execute('INSERT OR IGNORE INTO measurements VALUES(?,?,?,?,?,?)',(identifier,timestamp,point,value,unit,'csv')).rowcount
        inserted+=changed
        skipped+=1-changed
    require(store.db.execute('SELECT COUNT(*) FROM measurements').fetchone()[0]<=100000,'最多保存 10 万条测量值，请先备份')
    return {'imported':inserted,'skipped':skipped}


def import_csv(store,body):
    raw=text(body.get('csv',''),'CSV',True,3000000).lstrip('\ufeff')
    require(len(raw.encode('utf-8'))<=3000000,'文件超过 3 MB')
    try:
        rows=list(csv.reader(io.StringIO(raw,newline=''),strict=True))
    except csv.Error:
        raise Invalid('CSV 格式无效') from None
    require(rows and rows.pop(0)==['device_id','timestamp','point','value','unit'],'表头需为 device_id,timestamp,point,value,unit')
    rows=[r for r in rows if any(c.strip() for c in r)]
    require(1<=len(rows)<=10000 and all(len(r)==5 for r in rows),'每批需为 1–10000 行，每行 5 列')
    data=[dict(zip(('deviceId','timestamp','point','value','unit'),(c.strip() for c in r))) for r in rows]
    with store.db:
        state=store._begin(body.get('revision'))
        counts={d.get('code',''):sum(other.get('code')==d.get('code') for other in state['devices']) for d in state['devices']}
        codes={d['code']:d['id'] for d in state['devices'] if d.get('code') and counts[d['code']]==1}
        result=insert_samples(store,data,codes)
        store._save(state)
    return dict(store.state(),**result)


def note_action(store,body,resolve=False):
    with store.db:
        state=store._begin(body.get('revision'))
        if resolve:
            identifier=text(body.get('id',''),'异常编号',True)
            require(store.db.execute('SELECT 1 FROM field_notes WHERE id=?',(identifier,)).fetchone(),'异常记录不存在')
            store.db.execute("UPDATE field_notes SET conclusion=?,status='resolved',resolved_at=? WHERE id=?",(text(body.get('conclusion',''),'验证结论',True,2000),now(),identifier))
        else:
            identifier=uuid4().hex
            device_id=body.get('deviceId')
            require(any(d['id']==device_id for d in state['devices']),'请选择已登记的设备')
            store.db.execute('INSERT INTO field_notes VALUES(?,?,?,?,?,?,?,?)',(identifier,device_id,text(body.get('phenomenon',''),'观察现象',True,2000),text(body.get('hypothesis',''),'怀疑原因',False,2000),text(body.get('conclusion',''),'已有验证过程',False,2000),'pending',now(),''))
        store._save(state)
    return dict(store.state(),id=identifier)


def settings_action(store,body):
    method=body.get('method')
    require(method in ('unknown','export','api','gateway'),'接入方式无效')
    settings={'method':method,**{k:text(body.get(k,''),k,False,3000) for k in ('software','controller','notes')}}
    with store.db:
        state=store._begin(body.get('revision'))
        store.db.execute('UPDATE field_settings SET payload=? WHERE id=1',(json.dumps(settings,ensure_ascii=False),))
        store._save(state)
    return store.state()


def read_field(store,device_id='',point='',hours=24,mode='real'):
    settings=json.loads(store.db.execute('SELECT payload FROM field_settings WHERE id=1').fetchone()[0])
    if mode=='demo':
        end=datetime.now(timezone.utc).replace(minute=0,second=0,microsecond=0)
        points=['送风温度','回风温度','相对湿度']
        point=point if point in points else points[0]
        base={'送风温度':19,'回风温度':26,'相对湿度':56}[point]
        samples=[{'timestamp':(end-timedelta(minutes=10*(144-i))).isoformat(),'value':round(base+math.sin(i/11)*2,2),'unit':'%' if point=='相对湿度' else '°C'} for i in range(145)]
        return {'mode':'demo','devices':[{'id':'DEMO','name':'8号机组 · 示例','code':'DEMO-AHU08'}],'deviceId':'DEMO','point':point,'points':points,'samples':samples,'count':145,'total':435,'notes':[],'settings':settings}
    devices=store.state()['state']['devices']
    device_id=device_id if any(d['id']==device_id for d in devices) else (devices[0]['id'] if devices else '')
    points=[r[0] for r in store.db.execute('SELECT DISTINCT point FROM measurements WHERE device_id=? ORDER BY point',(device_id,))]
    point=point if point in points else (points[0] if points else '')
    rows=store.db.execute('SELECT timestamp,value,unit FROM measurements WHERE device_id=? AND point=? ORDER BY timestamp',(device_id,point)).fetchall()
    if rows and hours:
        cutoff=(datetime.fromisoformat(rows[-1][0].replace('Z','+00:00'))-timedelta(hours=hours)).isoformat(timespec='milliseconds').replace('+00:00','Z')
        rows=[r for r in rows if r[0]>=cutoff]
    count=len(rows)
    if len(rows)>800:
        rows=[rows[i] for i in sorted(set([round(i*(len(rows)-1)/799) for i in range(800)]))]
    cursor=store.db.execute('SELECT id,device_id,phenomenon,hypothesis,conclusion,status,created_at,resolved_at FROM field_notes ORDER BY created_at DESC')
    keys=['id','deviceId','phenomenon','hypothesis','conclusion','status','createdAt','resolvedAt']
    return {'mode':'real','devices':devices,'deviceId':device_id,'point':point,'points':points,'samples':[dict(zip(('timestamp','value','unit'),r)) for r in rows],'count':count,'total':store.db.execute('SELECT COUNT(*) FROM measurements').fetchone()[0],'notes':[dict(zip(keys,r)) for r in cursor],'settings':settings}


def migrate_legacy(store,body):
    incoming=body.get('data')
    require(isinstance(incoming,dict) and all(isinstance(incoming.get(k),list) for k in ('devices','samples','notes')),'请选择原现场维保工作台的 JSON 备份')
    with store.db:
        state=store._begin(body.get('revision'))
        require(not store.db.execute("SELECT 1 FROM capture_meta WHERE key='field_legacy_imported'").fetchone(),'原现场工作台数据已导入，避免重复请勿再次迁移')
        mapping={}
        for old in incoming['devices']:
            code=text(old.get('id',''),'旧设备编号',True,60)
            require(code not in mapping,'旧设备编号重复')
            name=text(old.get('name',''),'设备名',True,100)
            existing=[d for d in state['devices'] if d.get('code')==code]
            require(len(existing)<=1,'已有设备编号不唯一，需先核对')
            if existing:
                require(existing[0]['name']==name,'同编号设备名称不同，请人工核对后迁移')
                mapping[code]=existing[0]['id']
            else:
                identifier=uuid4().hex
                record=validate('devices',{'name':name,'code':code,'location':old.get('location',''),'model':old.get('model',''),'notes':old.get('notes',''),'status':'在用'},state)
                state['devices'].append(dict(record,id=identifier,createdAt=now()))
                mapping[code]=identifier
        imported=insert_samples(store,incoming['samples'],mapping)
        for note in incoming['notes']:
            require(note.get('deviceId') in mapping,'旧异常记录引用了不存在的设备')
            require(note.get('status') in ('pending','resolved'),'旧异常状态无效')
            store.db.execute('INSERT INTO field_notes VALUES(?,?,?,?,?,?,?,?)',(uuid4().hex,mapping[note['deviceId']],text(note.get('phenomenon',''),'观察现象',True),text(note.get('hypothesis',''),'怀疑原因'),text(note.get('conclusion',''),'验证结论'),note['status'],text(note.get('createdAt',''),'原记录时间',True),note.get('resolvedAt','')))
        settings=incoming.get('settings',{})
        require(isinstance(settings,dict) and settings.get('method','unknown') in ('unknown','export','api','gateway'),'旧接入设置无效')
        settings={'method':settings.get('method','unknown'),**{k:text(settings.get(k,''),k) for k in ('software','controller','notes')}}
        store.db.execute('UPDATE field_settings SET payload=? WHERE id=1',(json.dumps(settings,ensure_ascii=False),))
        store.db.execute("INSERT INTO capture_meta VALUES('field_legacy_imported',?)",(now(),))
        store._save(state)
    return dict(store.state(),**imported,devices=len(mapping),notes=len(incoming['notes']))
