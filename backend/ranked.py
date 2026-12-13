"""Server-authoritative ranked results, for a single running game-server instance.
Only completed human-only matches affect Elo. Forfeits penalize the forfeiter alone.
All settlement writes share a transaction and can be retried safely.
"""
import json, time, threading
from . import coach_history as history, match_records
from .games import GAMES

START=1000
K=32
FORFEIT=32
LOCK=threading.RLock()

def schema(db):
    db.execute('''CREATE TABLE IF NOT EXISTS jack_rank_matches (
        id TEXT PRIMARY KEY, game TEXT NOT NULL, instance TEXT NOT NULL, started DOUBLE PRECISION NOT NULL,
        ended DOUBLE PRECISION, status TEXT NOT NULL, reason TEXT NOT NULL, scores TEXT NOT NULL)''')
    db.execute('''CREATE TABLE IF NOT EXISTS jack_rank_players (
        match_id TEXT NOT NULL, seat INTEGER NOT NULL, account_id TEXT NOT NULL, name TEXT NOT NULL,
        rating_before INTEGER NOT NULL, rating_after INTEGER NOT NULL, outcome TEXT NOT NULL,
        disconnects INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(match_id,seat), UNIQUE(match_id,account_id))''')
    db.execute('''CREATE TABLE IF NOT EXISTS jack_rank_ratings (
        account_id TEXT NOT NULL, game TEXT NOT NULL, rating INTEGER NOT NULL, played INTEGER NOT NULL,
        won INTEGER NOT NULL, lost INTEGER NOT NULL, draws INTEGER NOT NULL, forfeits INTEGER NOT NULL,
        PRIMARY KEY(account_id,game))''')
    db.execute('CREATE TABLE IF NOT EXISTS jack_rank_active (account_id TEXT PRIMARY KEY, match_id TEXT NOT NULL)')
    db.execute('CREATE INDEX IF NOT EXISTS jack_rank_board ON jack_rank_ratings(game,rating DESC)')
    db.execute('CREATE INDEX IF NOT EXISTS jack_rank_history ON jack_rank_players(account_id,match_id)')
    # The game server uses one worker. A prior process's in-memory games cannot resume.
    db.execute("UPDATE jack_rank_players SET outcome='no_contest' WHERE outcome='active' AND match_id IN (SELECT id FROM jack_rank_matches WHERE status='active' AND instance<>"+('%s' if history.os.getenv('DATABASE_URL') else '?')+")",(match_records.INSTANCE,))
    ph='%s' if history.os.getenv('DATABASE_URL') else '?'
    db.execute(f"UPDATE jack_rank_matches SET status='interrupted',reason='server_restart',ended={ph} WHERE status='active' AND instance<>{ph}",(time.time(),match_records.INSTANCE))
    db.execute("DELETE FROM jack_rank_active WHERE match_id IN (SELECT id FROM jack_rank_matches WHERE status<>'active')")

def rank(rating):
    for threshold,title in [(2300,'Grandmaster'),(2000,'Master'),(1700,'Diamond'),(1450,'Platinum'),(1200,'Gold'),(1000,'Silver')]:
        if rating>=threshold:return title
    return 'Bronze'

def expected(a,b):
    return 1/(1+10**(max(-4000,min(4000,b-a))/400))

def changes(game, ratings, winners, draw=False):
    """Team Elo for partnership games; average pairwise Elo for free-for-all.
    Hearts/Cheat non-winners tie each other for rating purposes.
    """
    if len(ratings)!=4:raise ValueError('Four ratings required')
    win=set(winners)
    if not draw and (not win or not win.issubset(range(4))):raise ValueError('Invalid winners')
    if game in ('spades','euchre'):
        if not draw and win not in ({0,2},{1,3}):raise ValueError('Invalid partnership winners')
        a=(ratings[0]+ratings[2])/2;b=(ratings[1]+ratings[3])/2
        actual=.5 if draw else float(0 in win)
        delta=round(K*(actual-expected(a,b)))
        return [delta,-delta,delta,-delta]
    if not draw and len(win)!=1:raise ValueError('Invalid free-for-all winner')
    out=[]
    for i,r in enumerate(ratings):
        total=0
        for j,other in enumerate(ratings):
            if i==j:continue
            actual=.5 if draw or (i in win)==(j in win) else float(i in win)
            total+=actual-expected(r,other)
        out.append(round(K*total/3))
    return out

def ensure_rating(db,p,uid,game):
    db.execute('INSERT INTO jack_rank_ratings VALUES ('+','.join([p]*8)+') ON CONFLICT DO NOTHING',(uid,game,START,0,0,0,0,0))
    return int(db.execute(f'SELECT rating FROM jack_rank_ratings WHERE account_id={p} AND game={p}',(uid,game)).fetchone()[0])

def active(uid):
    if not uid:return False
    with LOCK, history.database() as (db,p):
        schema(db)
        return bool(db.execute(f'SELECT 1 FROM jack_rank_active WHERE account_id={p}',(uid,)).fetchone())

def player_rating(uid,game):
    with LOCK, history.database() as (db,p):
        schema(db)
        row=db.execute(f'SELECT rating FROM jack_rank_ratings WHERE account_id={p} AND game={p}',(uid,game)).fetchone()
        return int(row[0]) if row else START

def start(room):
    """Persist the roster before the first move. Never accept bots or duplicate accounts."""
    players=room.players
    ids=[getattr(x,'account_id',None) if x and not x.bot else None for x in players]
    if len(ids)!=4 or not all(ids) or len(set(ids))!=4:raise ValueError('Ranked requires four distinct accounts.')
    mid=match_records.match_id(room)
    with LOCK, history.database() as (db,p):
        schema(db)
        for uid in ids:
            if db.execute(f'SELECT 1 FROM jack_rank_active WHERE account_id={p}',(uid,)).fetchone():raise ValueError('A player already has an active ranked match.')
        db.execute('INSERT INTO jack_rank_matches VALUES ('+','.join([p]*8)+')',(mid,room.kind,match_records.INSTANCE,time.time(),None,'active','','[]'))
        for i,uid in enumerate(ids):
            rating=ensure_rating(db,p,uid,room.kind)
            db.execute('INSERT INTO jack_rank_players VALUES ('+','.join([p]*8)+')',(mid,i,uid,players[i].name,rating,rating,'active',0))
            db.execute('INSERT INTO jack_rank_active VALUES ('+p+','+p+')',(uid,mid))
    return mid

def disconnect(mid,seat):
    with LOCK, history.database() as (db,p):
        schema(db)
        db.execute(f"UPDATE jack_rank_players SET disconnects=disconnects+1 WHERE match_id={p} AND seat={p} AND outcome='active'",(mid,seat))

def read_result(db,p,mid):
    rows=db.execute(f'SELECT seat,name,rating_before,rating_after,outcome,disconnects FROM jack_rank_players WHERE match_id={p} ORDER BY seat',(mid,)).fetchall()
    return [dict(seat=s,name=n,before=b,after=a,delta=a-b,outcome=o,disconnects=d) for s,n,b,a,o,d in rows]

def settle(mid,game,points,winners=(),draw=False,forfeiter=None,reason=''):
    """A single idempotent transaction. A failed write must not change in-memory result."""
    with LOCK, history.database() as (db,p):
        schema(db)
        row=db.execute(f'SELECT game,status FROM jack_rank_matches WHERE id={p}',(mid,)).fetchone()
        if not row or row[0]!=game:raise ValueError('Unknown ranked match')
        if row[1]!='active':return read_result(db,p,mid)
        roster=db.execute(f'SELECT seat,account_id,rating_before FROM jack_rank_players WHERE match_id={p} ORDER BY seat',(mid,)).fetchall()
        if len(roster)!=4:raise ValueError('Invalid ranked roster')
        status='forfeit' if forfeiter is not None else 'completed'
        if forfeiter is not None and forfeiter not in range(4):raise ValueError('Invalid forfeiter')
        ratings=[r[2] for r in roster]
        deltas=[-FORFEIT if i==forfeiter else 0 for i in range(4)] if forfeiter is not None else changes(game,ratings,winners,draw)
        cur=db.execute(f"UPDATE jack_rank_matches SET status={p},reason={p},ended={p},scores={p} WHERE id={p} AND status='active'",(status,reason,time.time(),json.dumps(list(points)),mid))
        if cur.rowcount!=1:raise RuntimeError('Settlement already in progress')
        for seat,uid,before in roster:
            outcome=('forfeit' if seat==forfeiter else 'no_contest') if forfeiter is not None else 'draw' if draw else 'win' if seat in winners else 'loss'
            after=max(0,before+deltas[seat])
            if outcome!='no_contest':
                cur=db.execute(f'UPDATE jack_rank_ratings SET rating={p},played=played+1,won=won+{p},lost=lost+{p},draws=draws+{p},forfeits=forfeits+{p} WHERE account_id={p} AND game={p} AND rating={p}',(after,int(outcome=='win'),int(outcome in ('loss','forfeit')),int(outcome=='draw'),int(outcome=='forfeit'),uid,game,before))
                if cur.rowcount!=1:raise RuntimeError('Rating changed during match')
            db.execute(f'UPDATE jack_rank_players SET rating_after={p},outcome={p} WHERE match_id={p} AND seat={p}',(after,outcome,mid,seat))
        db.execute(f'DELETE FROM jack_rank_active WHERE match_id={p}',(mid,))
        return read_result(db,p,mid)

def interrupt(mid,reason='expired_room'):
    """Release a vanished room without penalizing any player's rating."""
    with LOCK,history.database() as (db,p):
        schema(db)
        db.execute(f"UPDATE jack_rank_matches SET status='interrupted',reason={p},ended={p} WHERE id={p} AND status='active'",(reason,time.time(),mid))
        db.execute(f"UPDATE jack_rank_players SET outcome='no_contest' WHERE match_id={p} AND outcome='active'",(mid,))
        db.execute(f'DELETE FROM jack_rank_active WHERE match_id={p}',(mid,))
    return True

def profile(uid):
    with LOCK,history.database() as (db,p):
        schema(db)
        rows=db.execute(f'SELECT game,rating,played,won,lost,draws,forfeits FROM jack_rank_ratings WHERE account_id={p}',(uid,)).fetchall()
        data={g:dict(game=g,rating=r,rank=rank(r),played=n,won=w,lost=l,draws=d,forfeits=f) for g,r,n,w,l,d,f in rows}
        return [data.get(g,dict(game=g,rating=START,rank=rank(START),played=0,won=0,lost=0,draws=0,forfeits=0)) for g in GAMES]

def leaderboard(game):
    if game not in GAMES:raise ValueError('Unknown game')
    with LOCK,history.database() as (db,p):
        schema(db)
        rows=db.execute(f'''SELECT a.name,r.rating,r.played,r.won,r.lost,r.draws,r.forfeits
            FROM jack_rank_ratings r JOIN jack_accounts a ON a.id=r.account_id
            WHERE r.game={p} AND r.played>0 ORDER BY r.rating DESC,r.won DESC,a.name_key ASC LIMIT 100''',(game,)).fetchall()
        return [dict(position=i+1,name=n,rating=r,rank=rank(r),played=m,won=w,lost=l,draws=d,forfeits=f) for i,(n,r,m,w,l,d,f) in enumerate(rows)]

def recent(uid,game):
    if game not in GAMES:raise ValueError('Unknown game')
    with LOCK,history.database() as (db,p):
        schema(db)
        rows=db.execute(f'''SELECT m.id,m.started,m.ended,m.status,m.reason,m.scores,s.seat,s.rating_before,s.rating_after,s.outcome,s.disconnects
            FROM jack_rank_players s JOIN jack_rank_matches m ON m.id=s.match_id
            WHERE s.account_id={p} AND m.game={p} ORDER BY m.started DESC LIMIT 30''',(uid,game)).fetchall()
        return [dict(id=mid,started=start,ended=end,status=status,reason=reason,scores=json.loads(scores),seat=seat,before=b,after=a,delta=a-b,outcome=o,disconnects=d,players=read_result(db,p,mid)) for mid,start,end,status,reason,scores,seat,b,a,o,d in rows]
