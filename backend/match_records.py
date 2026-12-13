"""V3.1 durable match attempts. Legacy completed history is kept in jack_coach_rounds.
Active/forfeit/interrupted are distinct from completed wins/losses. No secrets or hidden hands.
Single process, as in the existing App Platform deployment.
"""
import json, time, secrets, os
from . import settings
INSTANCE = ('vercel:'+os.getenv('JACK_STATE_NAMESPACE','jack-v180')) if settings.serverless() else secrets.token_hex(16)
DDL = '''CREATE TABLE IF NOT EXISTS jack_match_attempts (
 profile_hash TEXT NOT NULL, round_id TEXT NOT NULL, game TEXT NOT NULL,
 started_at DOUBLE PRECISION NOT NULL, updated_at DOUBLE PRECISION NOT NULL,
 instance_id TEXT NOT NULL, status TEXT NOT NULL, hands INTEGER NOT NULL, payload TEXT NOT NULL,
 PRIMARY KEY(profile_hash,round_id))'''

def prepare(db):
    db.execute(DDL)
    db.execute('CREATE INDEX IF NOT EXISTS jack_attempt_lookup ON jack_match_attempts(profile_hash,updated_at)')

def match_id(room):
    # The start timestamp is stable even when more events are appended.
    return f'{room.code}:{room.game.events[0]["timestamp"]}'

def summary(g, seat):
    # Only completed hands. Old fixtures / records may not have per-hand data.
    hands = getattr(g, 'hand_summaries', None)
    metrics = dict(g.metrics[seat])
    out = dict(points=g.points[seat], tricks=g.tricks[seat], bid=g.bids[seat], metrics=metrics)
    if hands is None or (not hands and g.finished):
        return dict(out, schema_version=1, format='legacy', hands_completed=None, total_tricks=None, total_bid=None)
    own = [dict(hand=h['hand'], points=h['points'][seat], tricks=h['tricks'][seat],
                bid=h['bids'][seat], trump=h['trump'], maker=h['maker'],
                team_bid_made=(h['tricks'][seat]+h['tricks'][(seat+2)%4]>=h['bids'][seat]+h['bids'][(seat+2)%4])
                    if g.kind=='spades' and h['bids'][seat] is not None else None,
                called_trump=(h['maker']==seat) if g.kind=='euchre' else None,
                calling_team_made=(h['tricks'][h['maker']]+h['tricks'][(h['maker']+2)%4]>=3) if g.kind=='euchre' and h['maker'] is not None else None)
           for h in hands]
    total=sum(h['tricks'] for h in own)
    total_bid=sum(h['bid'] or 0 for h in own) if g.kind=='spades' else None
    from .learning import samples
    return dict(out, learning_samples=samples(g,seat) if g.finished else {}, schema_version=2, format=getattr(g,'match_format','full'), hands_completed=len(own),
                total_tricks=total, tricks=total, total_bid=total_bid, bid=total_bid,
                last_hand_tricks=g.tricks[seat], last_hand_bid=g.bids[seat],
                hand_summaries=own)

def participants(room):
    for i,p in enumerate(room.players):
        if p and not p.bot and getattr(p,'coach_profile_hash',None):
            yield i,p.coach_profile_hash

def write(db, ph, room, seat, identity, status, payload=None):
    prepare(db)
    g=room.game; data=payload if payload is not None else summary(g,seat)
    data=dict(data,outcome=status,won=status=='win',ruleset='standard-v1.6.5' if getattr(g,'standard',False) else 'legacy')
    key=match_id(room)+f':{seat}'; now=time.time()
    db.execute('INSERT INTO jack_match_attempts VALUES ('+','.join([ph]*9)+') '
               'ON CONFLICT(profile_hash,round_id) DO UPDATE SET updated_at=excluded.updated_at, '
               'status=excluded.status,hands=excluded.hands,payload=excluded.payload '
               "WHERE jack_match_attempts.status='active'",
               (identity,key,g.kind,g.events[0]['timestamp'],now,INSTANCE,status,data.get('hands_completed') or 0,json.dumps(data)))

def checkpoint(room, seat=None, status='active'):
    from . import coach_history as history
    if getattr(room,'tutorial',False) or not room.game: return True
    try:
        people=list(participants(room))
        if seat is not None: people=[(i,key) for i,key in people if i==seat]
        if not people: return True
        with history.database() as (db,ph):
            for i,key in people: write(db,ph,room,i,key,status)
        return True
    except Exception as exc:
        print('Jack match checkpoint failed:',type(exc).__name__,flush=True)
        return False

def stats(db,ph,identity):
    prepare(db)
    # A previous process cannot resume its in-memory room. Preserve it as interrupted,
    # not as a loss, rather than silently losing the match on a deploy/restart.
    rows=db.execute(f'SELECT game,status,instance_id,COUNT(*),COALESCE(SUM(hands),0) FROM jack_match_attempts WHERE profile_hash={ph} GROUP BY game,status,instance_id',(identity,)).fetchall()
    out={}
    for game,status,instance,n,hands in rows:
        if status=='active' and instance!=INSTANCE:status='interrupted'
        a=out.setdefault(game,dict(forfeited=0,interrupted=0,active=0,hands_completed=0,versioned_completed=0))
        a['hands_completed']+=int(hands)
        if status in ('win','loss','draw'):a['versioned_completed']+=int(n)
        elif status=='forfeit':a['forfeited']+=int(n)
        elif status in ('active','interrupted'):a[status]+=int(n)
    return out

def noncompleted(db,ph,identity):
    prepare(db)
    rows=db.execute(f"SELECT game,updated_at,payload,round_id,status,instance_id FROM jack_match_attempts WHERE profile_hash={ph} AND status IN ('active','forfeit') ORDER BY updated_at DESC LIMIT 10",(identity,)).fetchall()
    return [dict(json.loads(p),game=g,finished_at=t,room=rid.split(':',1)[0],outcome='interrupted' if s=='active' else s,won=False)
            for g,t,p,rid,s,instance in rows if s!='active' or instance!=INSTANCE]
