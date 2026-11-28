"""Persistent decisions for the local inventory importer; SQLite transactions belong to its caller."""
import json
from hashlib import sha256
from uuid import uuid4


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def digest(value):
    return sha256(encode(value).encode()).hexdigest()


def get_review(db, phone, scope):
    row = db.execute('SELECT data FROM inventory_reviews WHERE phone_id=? AND scope=?', (phone, scope)).fetchone()
    return json.loads(row[0]) if row else None


def queue(db, phone, scope, kind, data):
    body = encode(data)
    db.execute("""INSERT INTO inventory_reviews(phone_id,scope,nonce,kind,data) VALUES(?,?,?,?,?)
                  ON CONFLICT(phone_id,scope) DO UPDATE SET nonce=excluded.nonce,kind=excluded.kind,data=excluded.data
                  WHERE inventory_reviews.data<>excluded.data""", (phone, scope, uuid4().hex, kind, body))


def notice(db, phone, scope, message, label='确认已阅读'):
    signature = digest(message)
    ack = db.execute('SELECT signature FROM inventory_review_ack WHERE phone_id=? AND scope=?',
                     (phone, scope)).fetchone()
    if not ack or ack[0] != signature:
        queue(db, phone, scope, 'notice', {'message':message, 'signature':signature, 'label':label})


def clear(db, phone, scope):
    db.execute('DELETE FROM inventory_reviews WHERE phone_id=? AND scope=?', (phone, scope))


def option(value, label):
    return {'value': value, 'label': label}

