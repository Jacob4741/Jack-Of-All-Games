"""Completed-match telemetry, with a durable PostgreSQL outbox.

The outbox is a regular table, not a hypertable. A batch's inserts and sent marker
commit together. No credentials, row payloads or raw exception details in logs.
"""
import json, os, time
from datetime import datetime, timezone
from . import coach_history, match_records, settings

BATCH=500
DDL="""CREATE TABLE IF NOT EXISTS jack_event_outbox (
 batch_id TEXT PRIMARY KEY, room TEXT NOT NULL, game TEXT NOT NULL,
 payload TEXT NOT NULL, created_at DOUBLE PRECISION NOT NULL,
 sent_at DOUBLE PRECISION, attempts INTEGER NOT NULL DEFAULT 0,
 next_attempt DOUBLE PRECISION NOT NULL DEFAULT 0)"""
COLUMNS="""SELECT a.attname, format_type(a.atttypid,a.atttypmod),
 a.attnotnull, a.atthasdef, a.attidentity, a.attgenerated
 FROM pg_attribute a WHERE a.attrelid=to_regclass('game_events')
 AND a.attnum>0 AND NOT a.attisdropped ORDER BY a.attnum"""
class EventSchemaError(Exception):pass

def report(stage,exc,game='-',batch='-'):
    d=getattr(exc,'diag',None)
    # Only identifiers and SQLSTATE: raw exception messages can contain row data.
    print('TIGER_EVENTS failure stage='+stage+' game='+game+' batch='+batch+
          ' error='+type(exc).__name__+' sqlstate='+str(getattr(exc,'sqlstate',None))+
          ' table='+str(getattr(d,'table_name',None))+
          ' column='+str(getattr(d,'column_name',None))+
          ' constraint='+str(getattr(d,'constraint_name',None)),flush=True)
    if isinstance(exc,EventSchemaError):print('TIGER_EVENTS schema '+str(exc),flush=True)

def schema(db):
    db.execute(DDL)
    db.execute('CREATE INDEX IF NOT EXISTS jack_event_outbox_pending ON jack_event_outbox(next_attempt,created_at) WHERE sent_at IS NULL')

def original_rows(r):
    # Existing event payload contract is retained (no private hands added).
    return [dict(e) for e in r.game.events]

def expansion_rows(r):
    g=r.game
    rows=[dict(e) for e in r.telemetry]
    # One completion marker, with the same event kind as the original engine.
    rows.append(dict(seq=len(rows)+1, timestamp=r.completed_at,
                     kind='finish', text='Match complete.', winners=list(g.winners),
                     points=list(g.points), draw=not bool(g.winners),
                     round=g.round))
    return rows

def action_event(r,seat,action):
    # Record the accepted action type only, never chosen cards or private fields.
    r.telemetry.append(dict(seq=len(r.telemetry)+1,timestamp=time.time(),
                            kind=action['type'],seat=seat,round=r.game.round))

def enqueue(r,mid,rows):
    if getattr(r,'_events_saved',False):return True
    if not rows:return False
    try:
        with coach_history.database() as (db,p):
            if p=='?':
                db.execute('CREATE TABLE IF NOT EXISTS game_events (room TEXT, seq INTEGER, recorded_at REAL, game TEXT, payload TEXT, PRIMARY KEY(room,seq))')
                db.executemany('INSERT OR IGNORE INTO game_events (room,seq,recorded_at,game,payload) VALUES (?,?,?,?,?)',
                               [(r.code,e['seq'],e['timestamp'],r.kind,json.dumps(e)) for e in rows])
            else:
                schema(db)
                with db.cursor() as cur:
                    cur.executemany('INSERT INTO jack_event_outbox (batch_id,room,game,payload,created_at) VALUES (%s,%s,%s,%s,%s) ON CONFLICT (batch_id) DO NOTHING',
                      [(mid+':'+str(i//BATCH),r.code,r.kind,json.dumps(rows[i:i+BATCH],separators=(',',':')),time.time()) for i in range(0,len(rows),BATCH)])
                if settings.serverless():
                    # The function may disappear immediately after the response. Flush this
                    # match's batches in the same transaction; retries are idempotent.
                    for i in range(0,len(rows),BATCH):
                        batch=mid+':'+str(i//BATCH)
                        queued=db.execute('SELECT payload,sent_at FROM jack_event_outbox WHERE batch_id=%s FOR UPDATE',(batch,)).fetchone()
                        if queued and queued[1] is None:
                            insert_batch(db,r.code,r.kind,json.loads(queued[0]))
                            db.execute("UPDATE jack_event_outbox SET sent_at=%s,payload='' WHERE batch_id=%s",(time.time(),batch))

        r._events_saved=True
        print('TIGER_EVENTS queued game='+r.kind+' events='+str(len(rows)),flush=True)
        return True
    except Exception as exc:
        report('enqueue',exc,r.kind)
        return False

def original(r):
    if not r.game or not r.game.finished or getattr(r,'tutorial',False) or getattr(r.game,'rank_void',False):return
    if not getattr(r,'_events_saved',False):enqueue(r,match_records.match_id(r),original_rows(r))

def expansion(r):
    if not r.game or not r.game.finished or getattr(r,'_events_saved',False):return
    if not r.completed_at:r.completed_at=time.time()
    enqueue(r,'expansion:'+r.match_id,expansion_rows(r))

def insert_batch(db,room,game,events):
    # Never replace or convert an existing Tiger Data hypertable.
    if not db.execute("SELECT to_regclass('game_events')").fetchone()[0]:
        db.execute('''CREATE TABLE IF NOT EXISTS game_events (
          room TEXT NOT NULL, seq INTEGER NOT NULL, recorded_at DOUBLE PRECISION NOT NULL,
          played_at TIMESTAMPTZ NOT NULL DEFAULT now(), game TEXT NOT NULL,
          payload TEXT NOT NULL, PRIMARY KEY(room,seq,played_at))''')
    info={name:(typ,required,default,identity,generated)
          for name,typ,required,default,identity,generated in db.execute(COLUMNS).fetchall()}
    required={'room','seq','game','payload'}
    if not required.issubset(info) or not {'played_at','recorded_at'}.intersection(info):
        raise EventSchemaError('missing expected columns: room, seq, game, payload and a timestamp')
    known=('room','seq','recorded_at','played_at','game','payload')
    names=[name for name in known if name in info and not info[name][3] and not info[name][4]]
    missing=[name for name,(typ,req,default,identity,generated) in info.items()
             if req and not default and not identity and not generated and name not in names]
    if missing:raise EventSchemaError('unsupported required columns: '+','.join(missing))
    if not required.issubset(names):raise EventSchemaError('expected writable event columns')
    from psycopg import sql
    from psycopg.types.json import Json,Jsonb
    def values(e):
        stamp=float(e['timestamp'])
        utc=datetime.fromtimestamp(stamp,timezone.utc)
        v={'room':room,'seq':int(e['seq']),'game':game}
        for name in ('played_at','recorded_at'):
            if name not in names:continue
            typ=info[name][0]
            if typ.startswith('timestamp'):
                v[name]=utc.replace(tzinfo=None) if 'without time zone' in typ else utc
            elif name=='recorded_at' and typ in ('double precision','real','numeric','bigint','integer'):
                v[name]=int(stamp) if typ in ('bigint','integer') else stamp
            else:raise EventSchemaError('unsupported timestamp type: '+name+' '+typ)
        typ=info['payload'][0]
        v['payload']=Jsonb(e) if typ=='jsonb' else Json(e) if typ=='json' else json.dumps(e,separators=(',',':'))
        return tuple(v[name] for name in names)
    stmt=sql.SQL('INSERT INTO game_events ({}) VALUES ({}) ON CONFLICT DO NOTHING').format(
        sql.SQL(',').join(map(sql.Identifier,names)),sql.SQL(',').join(sql.Placeholder()*len(names)))
    with db.cursor() as cur:
        cur.executemany(stmt,[values(e) for e in events])
        return cur.rowcount

def drain(limit=4):
    """Bounded worker tick. Database row lock and savepoint protect each batch."""
    if not os.getenv('DATABASE_URL'):return
    try:
        for _ in range(limit):
            result=None
            with coach_history.database() as (db,p):
                # No DDL on idle polls. The first queued match creates the outbox.
                if not db.execute("SELECT to_regclass('jack_event_outbox')").fetchone()[0]:return
                db.execute("SET LOCAL lock_timeout = '1000ms'")
                row=db.execute('SELECT batch_id,room,game,payload,attempts FROM jack_event_outbox WHERE sent_at IS NULL AND next_attempt<=%s ORDER BY created_at,batch_id LIMIT 1 FOR UPDATE SKIP LOCKED',(time.time(),)).fetchone()
                if not row:return
                bid,room,game,payload,attempts=row
                try:
                    with db.transaction():
                        events=json.loads(payload)
                        n=insert_batch(db,room,game,events)
                        db.execute("UPDATE jack_event_outbox SET sent_at=%s,payload='' WHERE batch_id=%s",(time.time(),bid))
                except Exception as exc:
                    report('insert',exc,game,bid)
                    db.execute('UPDATE jack_event_outbox SET attempts=attempts+1,next_attempt=%s WHERE batch_id=%s',(time.time()+min(300,5*2**min(attempts,6)),bid))
                else:result=(game,n,len(events))
            # Log only after the database connection context commits.
            if result:
                game,n,total=result
                print('TIGER_EVENTS inserted game='+game+' rows='+str(n)+' requested='+str(total),flush=True)
    except Exception as exc:report('drain',exc)
