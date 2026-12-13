"""Variable-seat casual tables. Authenticated, server-authoritative, single worker.
Existing ranked and learning systems are intentionally not used for different rulesets.
"""
import copy, json, secrets, threading, time
from dataclasses import dataclass,field
from pathlib import Path
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from . import REGISTRY, create
from .. import accounts, coach_history, archive, event_ingestion
from ..robot_names import robot_name
from .. import community, settings
from ..serverless_state import RoomMap
from ..community_engine import CommunityGame

router=APIRouter(prefix='/api/expansion')
LOCK=threading.RLock();ROOMS=RoomMap('expansion');MAX_ROOMS=150
RULES=json.loads((Path(__file__).parent/'rules.json').read_text(encoding='utf-8'))
SECOND_RULES=json.loads((Path(__file__).parent/'second_rules.json').read_text(encoding='utf-8'))
SECOND_GAMES=set(SECOND_RULES)
RULES.update(SECOND_RULES)
@dataclass
class Seat:
    account_id:str|None
    name:str
    bot:bool=False
    seen:float=field(default_factory=time.time)
    avatar:str|None=None
@dataclass
class Room:
    code:str
    kind:str
    n:int
    host:str
    public:bool=False
    players:list=field(default_factory=list)
    game:object=None
    revision:int=0
    touched:float=field(default_factory=time.time)
    next_bot:float=0
    saved:bool=False
    match_id:str=field(default_factory=lambda:secrets.token_hex(16))
    chat:list=field(default_factory=list)
    challenge_since:float=0
    bot_cursor:int=0
    voice_cache:dict=field(default_factory=dict)
    voice_calls:dict=field(default_factory=dict)
    voice_pending:set=field(default_factory=set)
    telemetry:list=field(default_factory=list)
    completed_at:float=0
    community_game:dict|None=None
class New(BaseModel):
    game:str
    players:int=2
    bots:bool=False
    public:bool=False
class Code(BaseModel):code:str=Field(max_length=12)
class Move(Code):
    action:dict
    revision:int|None=None
class Chat(Code):text:str=Field(min_length=1,max_length=240)
def me(req,write=False):
    if write:accounts.check_origin(req)
    return accounts.current(req)
def lookup(code):
    r=ROOMS.get(code.upper());
    if not r:raise HTTPException(404,'Table not found or expired.')
    return r
def seat(r,a):
    for i,p in enumerate(r.players):
        if p and not p.bot and p.account_id==a['id']:return i
    raise HTTPException(403,'You do not have a seat at this table.')
def occupied(r):return any(p and not p.bot for p in r.players)
def db_schema(db):
    db.execute('''CREATE TABLE IF NOT EXISTS jack_expansion_history (
      account_id TEXT NOT NULL,match_id TEXT NOT NULL,game TEXT NOT NULL,outcome TEXT NOT NULL,
      score DOUBLE PRECISION NOT NULL,finished_at DOUBLE PRECISION NOT NULL,details TEXT NOT NULL,
      PRIMARY KEY(account_id,match_id))''')
def record(r,only=None,outcome=None):
    if not r.game:return
    if r.game.finished:event_ingestion.expansion(r)
    if r.saved and only is None:return
    g=r.game;players=[p.name if p else 'Empty seat' for p in r.players]
    with coach_history.database() as (db,ph):
        db_schema(db)
        if only is None and g.finished:
            archive.write(db,ph,r.match_id,r.kind,r.players,dict(frames=getattr(g,'replay_frames',[]),truncated=getattr(g,'replay_truncated',False),final=archive.frame(g,r.kind),players=players))
        for i,p in enumerate(r.players):
            if not p or p.bot or (only is not None and i!=only):continue
            result=outcome or ('win' if i in g.winners else 'draw' if not g.winners and r.kind not in ('solitaire','blackjack','aces-up') else 'loss')
            if r.kind=='blackjack' and outcome is None:result='win' if g.points[i]>0 else 'draw' if g.points[i]==0 else 'loss'
            row=(p.account_id,r.match_id,r.kind,result,float(g.points[i]),time.time(),json.dumps(dict(players=players,rounds=g.round,seat=i,winners=g.winners,variant='community-v1.7.0' if r.community_game else 'document-v1.6.2' if r.kind in SECOND_GAMES else 'document-v1.6.0',title=r.community_game['name'] if r.community_game else None,creator=r.community_game['creator'] if r.community_game else None)))
            db.execute('INSERT INTO jack_expansion_history VALUES ('+','.join([ph]*7)+') ON CONFLICT DO NOTHING',row)
    if only is None:r.saved=True
def cleanup():
    now=time.time()
    for k,r in list(ROOMS.items()):
        if now-r.touched>7200 or not occupied(r):
            if r.game and r.game.finished and not getattr(r,'_events_saved',False):
                event_ingestion.expansion(r)
                if not getattr(r,'_events_saved',False):continue
            ROOMS.pop(k,None)
def start(r):
    if r.game:return
    for i,p in enumerate(r.players):
        if p is None:r.players[i]=Seat(None,robot_name(r.players),True,avatar='🤖')
    r.game=CommunityGame(r.community_game['spec'],secrets.randbits(128)) if r.community_game else create(r.kind,r.n,secrets.randbits(128));r.game.replay_frames=[];r.game.replay_kind=r.kind;archive.capture(r.game,r.kind);r.revision+=1;r.next_bot=time.time()+.4
    r.telemetry.append(dict(seq=1,timestamp=time.time(),kind='deal',round=r.game.round))
    if r.game.finished:record(r)
def advance(r):
    """Bot turns and reaction timeouts advance when a connected client polls.
    No external background tasks; all action transitions are serialized under LOCK.
    """
    g=r.game
    if not g:return
    if g.finished:
        if not r.saved or not getattr(r,'_events_saved',False):record(r)
        return
    now=time.time()
    if g.phase in ('reaction','grab') and r.kind in ('slap-jack','egyptian-rat-slap','spoons'):
        if not r.challenge_since:r.challenge_since=now
        if now-r.challenge_since<1.5:return
    elif g.phase in ('challenge','match'):
        if not r.challenge_since:r.challenge_since=now
        if now-r.challenge_since>=15:
            for i in range(r.n):
                opts=g.legal(i)
                safe=next((a for a in opts if a['type'] in ('accept','pass_match')),None)
                if safe:g.act(i,safe);event_ingestion.action_event(r,i,safe);r.revision+=1
            r.challenge_since=0
    else:r.challenge_since=0
    if now<r.next_bot:return
    for offset in range(r.n):
        i=(r.bot_cursor+offset)%r.n;p=r.players[i]
        if p and p.bot and g.legal(i):
            a=g.bot(i)
            if a is None:continue
            g.act(i,a);event_ingestion.action_event(r,i,a);r.revision+=1;r.bot_cursor=(i+1)%r.n
            r.next_bot=now+(.55 if r.kind=='speed' else .28);break
    if g.finished:record(r)
def view(r,i):
    r.touched=time.time();r.players[i].seen=r.touched
    return dict(code=r.code,match_id=r.match_id,kind=r.kind,community_game=r.community_game,host=r.players[i].account_id==r.host,seat=i,revision=r.revision,players=[None if p is None else dict(name=p.name,bot=p.bot,online=p.bot or time.time()-p.seen<30,avatar=p.avatar) for p in r.players],game=copy.deepcopy(r.game.view(i)) if r.game else None,chat=copy.deepcopy(r.chat[-40:]))
def add(r,a):
    for i,p in enumerate(r.players):
        if p and p.account_id==a['id']:return i
    if r.game or None not in r.players:raise HTTPException(409,'Table is full or already started.')
    if accounts.blocked(a,r):raise HTTPException(409,'Table unavailable.')
    i=r.players.index(None);r.players[i]=Seat(a['id'],a['name'],avatar=a.get('avatar'));r.revision+=1;return i
@router.get('/catalog')
def catalog():return RULES
@router.post('/create')
def new(data:New,req:Request):
    a=me(req,True);accounts.rate('expansion:create:'+a['id'],15,60)
    custom=community.resolve(data.game) if data.game.startswith('community-') else None
    if not (custom and data.players in custom['counts']) and (data.game not in REGISTRY or data.players not in REGISTRY[data.game][1]):raise HTTPException(400,'Unsupported game or player count.')
    with LOCK:
        cleanup()
        if len(ROOMS)>=MAX_ROOMS:raise HTTPException(503,'Table limit reached.')
        code=secrets.token_hex(3).upper()
        while code in ROOMS:code=secrets.token_hex(3).upper()
        r=Room(code,data.game,data.players,a['id'],data.public,[Seat(a['id'],a['name'],avatar=a.get('avatar'))]+[None]*(data.players-1),community_game=custom);ROOMS[code]=r
        if data.bots or data.players==1:start(r)
        return view(r,0)
@router.post('/match')
def match(data:New,req:Request):
    a=me(req,True);accounts.rate('expansion:match:'+a['id'],15,60)
    custom=community.resolve(data.game) if data.game.startswith('community-') else None
    if not (custom and data.players in custom['counts']) and (data.game not in REGISTRY or data.players not in REGISTRY[data.game][1]):raise HTTPException(400,'Unsupported game or player count.')
    with LOCK:
        cleanup()
        for r in ROOMS.values():
            if r.public and r.kind==data.game and r.n==data.players and not r.game and None in r.players and not accounts.blocked(a,r):return view(r,add(r,a))
        data.public=True;data.bots=False;return new(data,req)
@router.post('/join')
def join(data:Code,req:Request):
    a=me(req,True)
    with LOCK:r=lookup(data.code);return view(r,add(r,a))
@router.post('/start')
def begin(data:Code,req:Request):
    a=me(req,True)
    with LOCK:
        r=lookup(data.code);i=seat(r,a)
        if r.host!=a['id']:raise HTTPException(403,'Only the host may start.')
        start(r);return view(r,i)
@router.get('/state/{code}')
def state(code:str,req:Request):
    a=me(req)
    with LOCK:
        r=lookup(code);i=seat(r,a);advance(r);return view(r,i)
@router.post('/move')
def move(data:Move,req:Request):
    a=me(req,True)
    with LOCK:
        r=lookup(data.code);i=seat(r,a)
        if not r.game:raise HTTPException(409,'Start the game first.')
        # Revalidate action against the current authoritative state. Do not trust stale client options.
        # Speed and reaction-window games permit a different player's concurrent legal action.
        if data.revision!=r.revision and r.kind not in ('speed','cheat','copa','nertz','tichu'):raise HTTPException(409,'Table changed. Refresh and try again.')
        if data.revision!=r.revision and r.kind in ('cheat','copa'):raise HTTPException(409,'Reaction changed. Refresh and try again.')
        try:r.game.act(i,data.action)
        except (ValueError,KeyError,TypeError,IndexError):raise HTTPException(409,'That action is not legal in the current state.')
        event_ingestion.action_event(r,i,data.action)
        r.revision+=1;r.next_bot=time.time()+.28
        if r.game.finished:record(r)
        return view(r,i)
@router.post('/chat')
def chat(data:Chat,req:Request):
    a=me(req,True);accounts.rate('expansion:chat:'+a['id'],20,60)
    with LOCK:
        r=lookup(data.code);i=seat(r,a);r.chat.append(dict(name=a['name'],text=data.text.strip()));r.chat=r.chat[-40:];return view(r,i)
@router.post('/leave')
def leave(data:Code,req:Request):
    a=me(req,True)
    with LOCK:
        r=lookup(data.code);i=seat(r,a)
        if r.game:
            if r.game.finished:
                record(r)
                if not getattr(r,'_events_saved',False):raise HTTPException(503,'Match event storage unavailable; retry leaving the table.')
            else:record(r,i,'forfeit')
            r.players[i]=Seat(None,robot_name(r.players),True,avatar='🤖')
        else:r.players[i]=None
        if not occupied(r):ROOMS.pop(r.code,None)
        elif r.host==a['id']:r.host=next(p.account_id for p in r.players if p and not p.bot)
        r.revision+=1;return {'ok':True}
@router.get('/history')
def history(req:Request):
    a=me(req)
    with coach_history.database() as (db,p):
        db_schema(db);rows=db.execute(f'SELECT match_id,game,outcome,score,finished_at,details FROM jack_expansion_history WHERE account_id={p} ORDER BY finished_at DESC LIMIT 100',(a['id'],)).fetchall()
        return {'matches':[dict(id=m,game=g,outcome=o,score=s,at=t,details=json.loads(d)) for m,g,o,s,t,d in rows]}


def spectate(code,a):
    with LOCK:return archive.spectator(lookup(code),a)


class LogVoice(Code):
    first:int=Field(ge=1)
    last:int=Field(ge=1)
    offset:int=Field(default=0,ge=0)

def log_text(g,first,last):
    if not g or not g.events:raise HTTPException(409,'No game log yet')
    start=g.event_total-len(g.events)+1
    if not start<=first<=last<=g.event_total:raise HTTPException(409,'Game log changed; press Listen again')
    return '\n'.join(g.events[first-start:last-start+1])

@router.post('/voice')
async def log_voice(data:LogVoice,req:Request):
    # Narrate only a seated player's existing log, never client-supplied prose.
    import asyncio
    from ..main import synthesize
    a=await asyncio.to_thread(me,req,True)
    cache_key=(data.first,data.last,data.offset)
    with LOCK:
        r=lookup(data.code);seat(r,a)
        text=log_text(r.game,data.first,data.last)
        if data.offset>=len(text):raise HTTPException(400,'Invalid reading position')
        chunk=text[data.offset:data.offset+3200]
        if data.offset+len(chunk)<len(text) and ' ' in chunk:chunk=chunk.rsplit(' ',1)[0]
        end=data.offset+len(chunk)
        headers={'X-Jack-Next-Offset':str(end if end<len(text) else -1),'Cache-Control':'no-store'}
        if cache_key in r.voice_cache:return Response(r.voice_cache[cache_key],media_type='audio/mpeg',headers=headers)
        if cache_key in r.voice_pending:raise HTTPException(429,'Narration is already loading; try again')
        accounts.rate('expansion:voice:'+a['id'],25,600)
        if r.voice_calls.get(a['id'],0)>=25 or sum(r.voice_calls.values())>=80:raise HTTPException(429,'Voice limit reached for this table')
        r.voice_calls[a['id']]=r.voice_calls.get(a['id'],0)+1
        r.voice_pending.add(cache_key)
    try:
        mp3=await synthesize(chunk)
        with LOCK:
            r.voice_cache[cache_key]=mp3
            while len(r.voice_cache)>32:r.voice_cache.pop(next(iter(r.voice_cache)))
        return Response(mp3,media_type='audio/mpeg',headers=headers)
    finally:
        with LOCK:r.voice_pending.discard(cache_key)
