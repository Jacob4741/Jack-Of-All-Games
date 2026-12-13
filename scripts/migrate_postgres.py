"""Copy existing PostgreSQL application tables to a NEW, EMPTY Neon database.

Run from a trusted local machine, with the old app stopped for the final copy:
  python scripts/migrate_postgres.py          # read-only inventory
  python scripts/migrate_postgres.py --apply --source-frozen

Set JACK_SOURCE_DATABASE_URL and JACK_TARGET_DATABASE_URL in your shell or local .env.
Never commit credentials or exported private rows. No source writes, deletes or
provider provisioning. Reject unsupported schema features instead of silently losing data.
Tiger Data game_events is read through its logical table, including its chunks,
and recreated as ordinary PostgreSQL. Timescale extension metadata/views are not copied.
"""
import argparse, hashlib, os, re, sys
from pathlib import Path
from dotenv import load_dotenv
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

def tables(db):
    return [r[0] for r in db.execute("""SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND c.relkind IN ('r','p')
        AND (c.relname='game_events' OR c.relname LIKE 'jack\\_%' ESCAPE '\\')
        ORDER BY c.relname""").fetchall()]

def name(table):
    return sql.Identifier('public',table)

def columns(db,table):
    return db.execute("""SELECT a.attname,format_type(a.atttypid,a.atttypmod),a.attnotnull,
       pg_get_expr(d.adbin,d.adrelid),a.attidentity,a.attgenerated
       FROM pg_attribute a JOIN pg_class c ON a.attrelid=c.oid
       JOIN pg_namespace n ON c.relnamespace=n.oid
       LEFT JOIN pg_attrdef d ON a.attrelid=d.adrelid AND a.attnum=d.adnum
       WHERE n.nspname='public' AND c.relname=%s AND a.attnum>0 AND NOT a.attisdropped
       ORDER BY a.attnum""",(table,)).fetchall()

def constraints(db,table):
    return db.execute("""SELECT k.conname,k.contype,pg_get_constraintdef(k.oid,true)
       FROM pg_constraint k JOIN pg_class c ON k.conrelid=c.oid JOIN pg_namespace n ON c.relnamespace=n.oid
       WHERE n.nspname='public' AND c.relname=%s
       ORDER BY CASE WHEN k.contype='f' THEN 1 ELSE 0 END,k.conname""",(table,)).fetchall()

def indexes(db,table):
    return [r[0] for r in db.execute("""SELECT pg_get_indexdef(i.indexrelid)
        FROM pg_index i JOIN pg_class c ON i.indrelid=c.oid JOIN pg_namespace n ON c.relnamespace=n.oid
        WHERE n.nspname='public' AND c.relname=%s AND i.indisvalid
        AND NOT EXISTS(SELECT 1 FROM pg_constraint k WHERE k.conindid=i.indexrelid)
        ORDER BY i.indexrelid""",(table,)).fetchall()]

def count(db,t):
    return db.execute(sql.SQL('SELECT COUNT(*) FROM {}').format(name(t))).fetchone()[0]

def signature(db,t):
    # Order-independent comparison of full rows without printing private content.
    # Sort row hashes in SQL, stream the hashes, hash the complete multiset in Python.
    h=hashlib.sha256()
    query=sql.SQL("COPY (SELECT md5(row_to_json(t)::text) AS h FROM {} t ORDER BY h) TO STDOUT").format(name(t))
    with db.cursor().copy(query) as cp:
        for chunk in cp:h.update(chunk)
    return h.hexdigest()

def create_table(target,t,cols):
    parts=[]
    for col,typ,required,default,identity,generated in cols:
        # Current Jack tables use primitive SQL types. Fail closed for serial, generated,
        # extension/custom types or sequence defaults that require special migration.
        if identity or generated or default and 'nextval(' in default:
            raise RuntimeError('Sequence/generated column requires a reviewed migration: '+t+'.'+col)
        if not re.fullmatch(r'[A-Za-z0-9_ (),\[\]]+',typ):
            raise RuntimeError('Unsupported column type in '+t)
        part=sql.SQL('{} {}').format(sql.Identifier(col),sql.SQL(typ))
        if default:part+=sql.SQL(' DEFAULT ')+sql.SQL(default)
        if required:part+=sql.SQL(' NOT NULL')
        parts.append(part)
    target.execute(sql.SQL('CREATE TABLE {} ({})').format(name(t),sql.SQL(',').join(parts)))

def copy_table(source,target,t,cols):
    names=sql.SQL(',').join(sql.Identifier(x[0]) for x in cols)
    read=sql.SQL('COPY (SELECT {} FROM {}) TO STDOUT').format(names,name(t))
    write=sql.SQL('COPY {} ({}) FROM STDIN').format(name(t),names)
    with source.cursor().copy(read) as outgoing,target.cursor().copy(write) as incoming:
        for chunk in outgoing:incoming.write(chunk)

def migrate(source,target,apply=False):
    source.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
    for db in (source,target):
        db.execute("SET LOCAL timezone='UTC'")
        db.execute("SET LOCAL datestyle='ISO, YMD'")
        db.execute("SET LOCAL extra_float_digits=3")
        db.execute("SET LOCAL search_path=public,pg_catalog")
    selected=tables(source)
    if not selected:raise RuntimeError('No application tables found in source.')
    existing=tables(target)
    if existing:raise RuntimeError('Target is not empty. Create a new Neon database; no tables will be overwritten.')
    info={t:columns(source,t) for t in selected}
    totals={t:count(source,t) for t in selected}
    for t,n in totals.items():print(f'{t}: {n} rows')
    if not apply:
        print('Inventory only. Source unchanged; destination unchanged.')
        return
    for t in selected:create_table(target,t,info[t])
    for t in selected:copy_table(source,target,t,info[t])
    # Primary/unique/check constraints first, then foreign keys; no Timescale metadata.
    cons=[(t,k,typ,definition) for t in selected for k,typ,definition in constraints(source,t)]
    for t,k,typ,definition in sorted(cons,key=lambda x:x[2]=='f'):
        if typ not in ('p','u','c','f','x'):raise RuntimeError('Unsupported constraint: '+t+'.'+k)
        target.execute(sql.SQL('ALTER TABLE {} ADD CONSTRAINT {} {}').format(name(t),sql.Identifier(k),sql.SQL(definition)))
    for t in selected:
        for definition in indexes(source,t):target.execute(sql.SQL(definition))
    for t,n in totals.items():
        if count(target,t)!=n or signature(source,t)!=signature(target,t):
            raise RuntimeError('Verification failed: '+t)
        print('Verified:',t,n)
    print('All table counts and full-row fingerprints match. Committing destination transaction.')

def main():
    load_dotenv(Path(__file__).resolve().parent.parent/'.env')
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--apply',action='store_true');parser.add_argument('--source-frozen',action='store_true');args=parser.parse_args()
    if args.apply and not args.source_frozen:parser.error('--apply requires --source-frozen after stopping all old app writers')
    src=os.getenv('JACK_SOURCE_DATABASE_URL');dst=os.getenv('JACK_TARGET_DATABASE_URL')
    if not src or not dst:parser.error('Configure source and target URLs locally')
    a,b=conninfo_to_dict(src),conninfo_to_dict(dst)
    if (a.get('host'),a.get('port','5432'),a.get('dbname'))==(b.get('host'),b.get('port','5432'),b.get('dbname')):parser.error('Source and destination must be different databases')
    try:
        with psycopg.connect(src,connect_timeout=10) as source,psycopg.connect(dst,connect_timeout=10) as target:
            migrate(source,target,args.apply)
            if not args.apply:target.rollback()
    except Exception as exc:
        # Avoid leaking credentials/row data in exception details. RuntimeError is our own fixed messages.
        print('Migration stopped:',str(exc) if type(exc) is RuntimeError else type(exc).__name__,file=sys.stderr);return 1
    return 0
if __name__=='__main__':sys.exit(main())
