import asyncio, base64, os, secrets, time, json, sqlite3
from collections import OrderedDict
from pathlib import Path
from dataclasses import dataclass, field
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import Response
from pydantic import BaseModel, Field
from dotenv import load_dotenv
ROOT=Path(__file__).resolve().parent.parent
load_dotenv(ROOT/'.env')
import httpx
from .games import Game, GAMES, LESSONS
from .robot_names import robot_name
from . import coach_history as _jack_history, match_records as _jack_matches
from .game_rules import RULES, RULE_INSTRUCTION
from . import ranked as _rank, archive as _archive, event_ingestion as _events
from . import learning as _jack_learning
from . import accounts as _jack_accounts, tutorials as _jack_tutorials, coach_bridge as _jack_bridge

from . import settings
from .serverless_state import RoomMap, StateMiddleware
app=FastAPI(title='DeckTogether')
origins=sorted(settings.origins())
app.add_middleware(CORSMiddleware,allow_origins=origins,allow_methods=['GET','POST'],allow_headers=['*'])
ROOMS=RoomMap('classic')
app.add_middleware(StateMiddleware)
TURN_SECONDS=60
DISCONNECT_GRACE=120
RANK_QUEUE_LOCK=asyncio.Lock()

@dataclass
class Player:
    name:str
    token:str=field(default_factory=lambda:secrets.token_urlsafe(24))
    bot:bool=False
    ws:object=None
    seen:float=field(default_factory=time.time)

@dataclass
class Room:
    code:str
    kind:str
    difficulty:str
    public:bool=False
    players:list=field(default_factory=lambda:[None]*4)
    game:object=None
    chat:list=field(default_factory=list)
    lock:asyncio.Lock=field(default_factory=asyncio.Lock)
    bot_task:object=None
    deadline:float=0
    reports:dict=field(default_factory=dict)
    audio:dict=field(default_factory=dict)
    voice_calls:dict=field(default_factory=dict)
    saved:bool=False
    host:int=0
    tutorial:bool=False
    match_format:str="full"
    disconnect_tasks:dict=field(default_factory=dict)
    checkpoint_hands:int=-1
    ranked:bool=False
    ranked_id:str|None=None
    ranked_result:list=field(default_factory=list)
    rank_reason:str=''
    rank_retry:object=None
    queued_at:float=field(default_factory=time.time)
    touched:float=field(default_factory=time.time)
    bot_due:float=0
    revision:int=0

class Join(BaseModel):
    coach_identity: str = ""
    tutorial: bool = False
    match_format: str = "full"
    name:str='Player'
    game:str='spades'
    difficulty:str='medium'
    code:str=''
    public:bool=False
class Auth(BaseModel):
    code:str
    token:str
class Voice(Auth):
    event:int|None=None
    end_event:int|None=None
    log:bool=False
    offset:int=0
class AskJack(BaseModel):
    message:str
    playerName:str='Player'
    gameKind:str|None=None
    conversation:list[dict[str,str]]=Field(default_factory=list,max_length=8)
    code:str|None=None
    token:str|None=None

@dataclass
class SpokenReply:
    text:str
    owner:str|None
    expires:float
    mp3:bytes|None=None
    lock:asyncio.Lock=field(default_factory=asyncio.Lock)

spoken_replies=OrderedDict()

async def synthesize(text):
    key=settings.credential('elevenlabs','ELEVENLABS_API_KEY')
    voice_id=settings.credential('elevenlabs','ELEVENLABS_VOICE_ID')
    if not key or not voice_id:
        raise HTTPException(503,'ElevenLabs narration is not configured.')
    try:
        async with httpx.AsyncClient(timeout=25) as client:
            response=await client.post(f'https://api.elevenlabs.io/v1/text-to-speech/{voice_id}',
                headers={'xi-api-key':key,'Accept':'audio/mpeg'},
                json={'text':text,'model_id':os.getenv('ELEVENLABS_MODEL') or 'eleven_multilingual_v2'})
            response.raise_for_status()
            if not response.content:raise HTTPException(502,'ElevenLabs returned empty audio.')
            return response.content
    except httpx.HTTPError as exc:
        raise HTTPException(502,'ElevenLabs could not generate narration.') from exc


def get_room(code):
    r=ROOMS.get(code.strip().upper())
    if not r: raise HTTPException(404,'Room not found')
    return r

def seat_for(r,token):
    for i,p in enumerate(r.players):
        if p and not p.bot and secrets.compare_digest(p.token,token): return i
    raise HTTPException(403,'Invalid player token')

def join_room(r,name):
    if r.game or None not in r.players: raise HTTPException(409,'Room has started or is full')
    i=r.players.index(None); p=Player(name.strip()[:25] or 'Player'); r.players[i]=p
    return dict(code=r.code,token=p.token,seat=i)

def join_account(r,req,account):
    if account and any(p and not p.bot and getattr(p,"account_id",None)==account["id"] for p in r.players):
        raise HTTPException(409,"You already have a seat at this table")
    result=_jack_history.join(join_room,r,account['name'] if account else req.name,'' if account else req.coach_identity)
    if account:
        p=r.players[result['seat']];p.account_id=account['id'];p.avatar=account['avatar'];p.coach_profile_hash=_jack_accounts.digest('account:'+account['id'])
    return result

async def broadcast(r):
    if settings.serverless():return
    for i,p in enumerate(r.players):
        if p and p.ws:
            try:
                await p.ws.send_json(dict(type='state',code=r.code,kind=r.kind,difficulty=r.difficulty,public=r.public,seat=i,host=r.host,match_format=r.match_format,ranked=r.ranked,ranked_result=r.ranked_result,rank_reason=r.rank_reason,rank_paused=bool(r.ranked and r.game and not r.game.finished and any(not x or not x.ws for x in r.players)),
                    players=[dict(name=x.name,bot=x.bot,online=bool(x.ws) or x.bot,avatar="🤖" if x.bot else getattr(x,"avatar",None)) if x else None for x in r.players],
                    tutorial=_jack_tutorials.view(r.game) if r.tutorial and r.game else None,
                    game=r.game.view(i) if r.game else None,deadline=r.deadline,chat=r.chat[-40:]))
            except Exception:
                if r.ranked:await mark_disconnected(r,i,p)
                else:p.ws=None

def save_events(r):
    if r.tutorial or not r.game or not r.game.finished or (r.ranked and (not r.ranked_result or getattr(r.game,'rank_void',False))):return
    # Independent sinks: a replay or coach failure must not prevent telemetry.
    _events.original(r)
    _jack_history.save_round(r)
    if not getattr(r,'_replay_saved',False):
        try:_archive.save_original(r);r._replay_saved=True
        except Exception as exc:print('Replay persistence failed:',type(exc).__name__,flush=True)
    r.saved=bool(getattr(r,'_events_saved',False))

async def event_worker():
    while True:
        await asyncio.to_thread(_events.drain)
        await asyncio.sleep(10)

@app.on_event('startup')
async def start_event_worker():
    if os.getenv('DATABASE_URL') and not settings.serverless():
        print('TIGER_EVENTS worker started interval=10s',flush=True)
        app.state.event_worker=asyncio.create_task(event_worker())

@app.on_event('shutdown')
async def stop_event_worker():
    task=getattr(app.state,'event_worker',None)
    if task:
        task.cancel()
        try:await task
        except asyncio.CancelledError:pass

def timeout_move(g):
    actions = g.legal_actions(g.turn)
    action = next((a for a in actions if a['type'] in ('pass','accept')), None)
    g.note(f'Seat {g.turn+1} ran out of time.', 'timeout', seat=g.turn)
    g.act(g.turn, action or g.rng.choice(actions))

async def scheduled_move(r, delay):
    await asyncio.sleep(delay)
    async with r.lock:
        if r.bot_task is not asyncio.current_task(): return
        g=r.game
        if r.ranked:
            if any(not x or not x.ws for x in r.players):return
            if not await rank_forfeit(r,g.turn,'turn_timeout'):
                r.bot_task=asyncio.create_task(scheduled_move(r,5))
            await broadcast(r)
            return
        if r.players[g.turn].bot:
            g.act(g.turn,g.bot_action(g.turn,r.difficulty))
        else:
            timeout_move(g)
        schedule_turn(r)
        await checkpoint_turn(r)
        await broadcast(r)

def schedule_turn(r):
    if settings.serverless():
        r.deadline=0;r.bot_due=0
        if r.tutorial or not r.game or r.game.finished:return
        if r.ranked and any(not x or not x.ws for x in r.players):return
        if r.players[r.game.turn].bot:r.bot_due=time.time()+.55
        else:r.deadline=time.time()+TURN_SECONDS
        return
    if r.bot_task and r.bot_task is not asyncio.current_task(): r.bot_task.cancel()
    r.bot_task=None
    r.deadline=0
    if r.tutorial or not r.game or r.game.finished: return
    if r.ranked and any(not x or not x.ws for x in r.players):return
    bot=r.players[r.game.turn].bot
    if not bot: r.deadline=time.time()+TURN_SECONDS
    r.bot_task=asyncio.create_task(scheduled_move(r, .55 if bot else TURN_SECONDS))

async def rank_forfeit(r,seat,reason):
    if not r.game or r.game.finished:return False
    try:
        result=await asyncio.to_thread(_rank.settle,r.ranked_id,r.kind,r.game.points,forfeiter=seat,reason=reason)
    except Exception as exc:
        print('Ranked forfeit persistence failed:',type(exc).__name__,flush=True);return False
    r.ranked_result=result;r.rank_reason=reason
    r.game.note(f'Seat {seat+1} forfeited. Other players receive no contest.', 'forfeit',seat=seat)
    r.game.finished=True;r.game.phase='finished';r.game.rank_void=True;r.game.winners=[]
    schedule_turn(r)
    return True

async def finalize_rank(r):
    if r.ranked_result:return True
    try:
        r.ranked_result=await asyncio.to_thread(_rank.settle,r.ranked_id,r.kind,r.game.points,r.game.winners,r.game.draw)
        return True
    except Exception as exc:
        print('Ranked settlement failed:',type(exc).__name__,flush=True);return False

async def retry_rank(r):
    while ROOMS.get(r.code) is r and not r.ranked_result:
        await asyncio.sleep(5)
        async with r.lock:
            if await finalize_rank(r):
                await asyncio.to_thread(save_events,r)
                await broadcast(r)
                return

async def start_rank(r):
    if r.game or not all(x and not x.bot and x.ws for x in r.players):return False
    r.game=Game(r.kind,match_format='full',standard=True)
    try:r.ranked_id=await asyncio.to_thread(_rank.start,r)
    except Exception as exc:
        r.game=None
        print('Ranked start failed:',type(exc).__name__,flush=True)
        return False
    schedule_turn(r)
    return True

async def mark_disconnected(r,i,p):
    if r.players[i] is not p or not p.ws:return
    p.ws=None
    if r.ranked and r.game and not r.game.finished:
        schedule_turn(r)
        try:await asyncio.to_thread(_rank.disconnect,r.ranked_id,i)
        except Exception as exc:print('Ranked disconnect record failed:',type(exc).__name__,flush=True)
    pending=r.disconnect_tasks.get(i)
    if pending:pending.cancel()
    r.disconnect_tasks[i]=asyncio.create_task(disconnect_after(r,i,p))

async def checkpoint_turn(r):
    if r.tutorial or not r.game: return
    if r.ranked:
        if r.game.finished:
            if await finalize_rank(r):await asyncio.to_thread(save_events,r)
            elif not settings.serverless() and (not r.rank_retry or r.rank_retry.done()):r.rank_retry=asyncio.create_task(retry_rank(r))
        return
    if r.game.finished:
        await asyncio.to_thread(save_events,r)
    elif r.checkpoint_hands!=len(r.game.hand_summaries):
        if await asyncio.to_thread(_jack_matches.checkpoint,r):r.checkpoint_hands=len(r.game.hand_summaries)

async def leave_seat(r,i,reason='left_table'):
    # Persist forfeiture before dropping the player's identity. On DB failure, leave the seat intact.
    p=r.players[i]
    if not p or p.bot:return True
    if r.ranked:
        if r.game and not r.game.finished:
            if not await rank_forfeit(r,i,reason):return False
        elif r.game and not await finalize_rank(r):return False
        if r.game and not getattr(r.game,'rank_void',False):
            await asyncio.to_thread(save_events,r)
            if os.getenv('DATABASE_URL') and not getattr(r,'_events_saved',False):return False
        pending=r.disconnect_tasks.pop(i,None)
        if pending and pending is not asyncio.current_task():pending.cancel()
        r.players[i]=None
        if not any(r.players):
            ROOMS.pop(r.code,None)
            if r.bot_task and r.bot_task is not asyncio.current_task():r.bot_task.cancel()
        elif r.host==i:r.host=next(k for k,x in enumerate(r.players) if x)
        return True
    if r.game and r.game.finished:
        await asyncio.to_thread(save_events,r)
        if not r.tutorial and os.getenv('DATABASE_URL') and not getattr(r,'_events_saved',False):return False
        if not r.tutorial and getattr(p,'coach_profile_hash',None) and not getattr(r,'_coach_saved',False):return False
    if r.game and not r.game.finished and not r.tutorial:
        if not await asyncio.to_thread(_jack_matches.checkpoint,r,i,'forfeit'):return False
        r.game.note(f'Seat {i+1} forfeited; a bot may finish the table.', 'forfeit',seat=i)
    pending=r.disconnect_tasks.pop(i,None)
    if pending and pending is not asyncio.current_task():pending.cancel()
    r.players[i]=Player(robot_name(r.players),bot=True) if r.game else None
    active=[k for k,x in enumerate(r.players) if x and not x.bot]
    if not active:
        ROOMS.pop(r.code,None)
        if r.bot_task and r.bot_task is not asyncio.current_task():r.bot_task.cancel()
        for t in r.disconnect_tasks.values():
            if t is not asyncio.current_task():t.cancel()
        r.disconnect_tasks.clear()
    else:
        if i==r.host:r.host=active[0]
        if r.game and i==r.game.turn:schedule_turn(r)
    return True

async def disconnect_after(r,i,p):
    await asyncio.sleep(DISCONNECT_GRACE)
    # Retry storage failure without erasing the account's seat. Reconnect cancels this task.
    while True:
        async with r.lock:
            if ROOMS.get(r.code) is not r or r.players[i] is not p or p.ws:return
            if await leave_seat(r,i,'disconnect_timeout'):
                await broadcast(r)
                return
        await asyncio.sleep(15)

@app.get('/api/health')
def health(): return {'ok':True,'version':settings.VERSION,'serverless':settings.serverless(),'room_transport':'http' if settings.serverless() else 'websocket','redis_configured':settings.redis_ready(),'database':settings.database_provider(),'database_configured':bool(os.getenv('DATABASE_URL')),'mastra':bool(_jack_bridge.agent_url()),'mastra_workflow':bool(_jack_bridge.workflow_url()),'gemini':bool(settings.credential('gemini','GEMINI_API_KEY') and settings.credential('gemini','GEMINI_MODEL')),'elevenlabs':bool(settings.credential('elevenlabs','ELEVENLABS_API_KEY') and settings.credential('elevenlabs','ELEVENLABS_VOICE_ID')),'solana':bool(settings.credential('solana','SOLANA_ISSUER_KEYPAIR')),'tiger_data':settings.database_provider()=='tiger_data'}

# Public aggregate analytics; keep SQL and cache logic in its own module.
from .analytics import router as analytics_router
app.include_router(analytics_router)
from .community import router as community_router
app.include_router(community_router)
app.include_router(_archive.router)

@app.get('/api/jack/spectate/{code}')
async def spectate(code:str,request:Request):
    a=await asyncio.to_thread(_jack_accounts.current,request)
    _jack_accounts.rate('spectate:'+a['id'],90,60)
    r=ROOMS.get(code.upper())
    if r is not None:
        async with r.lock:return await asyncio.to_thread(_archive.spectator,r,a)
    from .expansion import api as expansion
    return await asyncio.to_thread(expansion.spectate,code,a)


async def cleanup_cloud_rooms():
    if not settings.serverless():return
    now=time.time()
    for code,r in list(ROOMS.items()):
        if now-r.touched<7200:continue
        try:
            if r.ranked and r.game and not r.game.finished and r.ranked_id:
                await asyncio.to_thread(_rank.interrupt,r.ranked_id)
            elif r.game and r.game.finished:
                if r.ranked and not await finalize_rank(r):continue
                await asyncio.to_thread(save_events,r)
                if not r.tutorial and (not getattr(r,'_events_saved',False) or (any(getattr(p,'coach_profile_hash',None) for p in r.players if p) and not getattr(r,'_coach_saved',False))):continue
            elif r.game and not r.tutorial:
                if not await asyncio.to_thread(_jack_matches.checkpoint,r,None,'interrupted'):continue
            ROOMS.pop(code,None)
        except Exception as exc:print('Room expiry failed:',type(exc).__name__,flush=True)

@app.post('/api/create')
async def create(req:Join, request:Request):
    _jack_accounts.check_origin(request)
    account=await asyncio.to_thread(_jack_accounts.current,request,_jack_accounts.require_account())
    if req.match_format not in ('full','quick'):raise HTTPException(400,'Invalid match format')
    if req.game not in GAMES or req.difficulty not in ('easy','medium','hard'): raise HTTPException(400,'Invalid game or difficulty')
    await cleanup_cloud_rooms()
    if len(ROOMS)>=300: raise HTTPException(503,'Demo server room limit reached')
    code=secrets.token_hex(3).upper()
    while code in ROOMS: code=secrets.token_hex(3).upper()
    r=Room(code,req.game,req.difficulty,req.public and not req.tutorial);r.tutorial=req.tutorial; r.match_format="full" if req.tutorial or req.game=="cheat" else req.match_format; ROOMS[code]=r
    return join_account(r,req,account)

@app.post('/api/join')
async def join(req:Join, request:Request):
    _jack_accounts.check_origin(request)
    account=await asyncio.to_thread(_jack_accounts.current,request,_jack_accounts.require_account())
    r=get_room(req.code)
    if r.tutorial or r.ranked:raise HTTPException(409,"Use ranked matchmaking for ranked tables; tutorials are private")
    async with r.lock:
        if await asyncio.to_thread(_jack_accounts.blocked,account,r):raise HTTPException(409,"Table unavailable")
        result=join_account(r,req,account); await broadcast(r); return result

@app.post('/api/match')
async def match(req:Join, request:Request):
    _jack_accounts.check_origin(request)
    account=await asyncio.to_thread(_jack_accounts.current,request,_jack_accounts.require_account())
    req.tutorial=False
    await cleanup_cloud_rooms()
    if req.match_format not in ("full","quick"):raise HTTPException(400,"Invalid match format")
    if req.game=="cheat":req.match_format="full"
    for r in list(ROOMS.values()):
        if not r.ranked and r.public and r.kind==req.game and r.difficulty==req.difficulty and r.match_format==req.match_format:
            async with r.lock:
                if not r.game and None in r.players:
                    if await asyncio.to_thread(_jack_accounts.blocked,account,r):continue
                    result=join_account(r,req,account); await broadcast(r); return result
    req.public=True; return await create(req,request)

@app.post('/api/ranked/match')
async def ranked_match(req:Join,request:Request):
    _jack_accounts.check_origin(request)
    a=await asyncio.to_thread(_jack_accounts.current,request)
    _jack_accounts.rate('ranked:'+a['id'],20,60)
    if req.game not in GAMES:raise HTTPException(400,'Unknown ranked game')
    async with RANK_QUEUE_LOCK:
        await cleanup_cloud_rooms()
        for r in list(ROOMS.values()):
            if not r.ranked or (r.game and r.game.finished):continue
            for i,p in enumerate(r.players):
                if p and getattr(p,'account_id',None)==a['id']:
                    if r.kind!=req.game:raise HTTPException(409,'Leave your current ranked queue or match first.')
                    return dict(code=r.code,token=p.token,seat=i,ranked=True)
        if await asyncio.to_thread(_rank.active,a['id']):raise HTTPException(409,'A ranked match is still being settled.')
        rating=await asyncio.to_thread(_rank.player_rating,a['id'],req.game)
        candidates=[r for r in ROOMS.values() if r.ranked and r.kind==req.game and not r.game and None in r.players]
        candidates.sort(key=lambda r:(abs(rating-sum(getattr(p,'queue_rating',1000) for p in r.players if p)/max(1,sum(p is not None for p in r.players))),r.queued_at))
        for r in candidates:
            async with r.lock:
                if ROOMS.get(r.code) is not r or r.game or None not in r.players:continue
                if await asyncio.to_thread(_jack_accounts.blocked,a,r):continue
                result=join_account(r,req,a);r.players[result['seat']].queue_rating=rating
                p=r.players[result['seat']]
                if not settings.serverless():r.disconnect_tasks[result['seat']]=asyncio.create_task(disconnect_after(r,result['seat'],p))
                await broadcast(r)
                return dict(result,ranked=True)
        if len(ROOMS)>=300:raise HTTPException(503,'Room limit reached')
        code=secrets.token_hex(3).upper()
        while code in ROOMS:code=secrets.token_hex(3).upper()
        r=Room(code,req.game,'medium');r.ranked=True;ROOMS[code]=r
        result=join_account(r,req,a);r.players[result['seat']].queue_rating=rating
        # Expire a queue seat if its HTTP client never opens the WebSocket.
        p=r.players[result['seat']]
        if not settings.serverless():r.disconnect_tasks[result['seat']]=asyncio.create_task(disconnect_after(r,result['seat'],p))
        return dict(result,ranked=True)

@app.get('/api/jack/ranked')
def ranked_profile(request:Request,game:str='spades'):
    a=_jack_accounts.current(request)
    if game not in GAMES:raise HTTPException(400,'Unknown ranked game')
    return dict(ratings=_rank.profile(a['id']),leaderboard=_rank.leaderboard(game),history=_rank.recent(a['id'],game),game=game)

@app.websocket('/ws/{code}')
async def socket(ws:WebSocket,code:str):
    if settings.serverless():
        await ws.close(code=1008);return
    await ws.accept(); r=None; p=None
    try:
        if ws.headers.get('origin') and ws.headers.get('origin') not in origins:
            await ws.close(code=1008); return
        auth=await asyncio.wait_for(ws.receive_json(),10)
        r=get_room(code); i=seat_for(r,str(auth.get('token',''))); p=r.players[i]
        if r.ranked:
            a=await asyncio.to_thread(_jack_accounts.current,ws)
            if getattr(p,'account_id',None)!=a['id']:raise HTTPException(403,'Not your ranked seat')
        async with r.lock:
            if r.players[i] is not p:raise HTTPException(403,'Seat expired')
            was_missing=not p.ws
            if p.ws and p.ws is not ws: await p.ws.close(code=1000)
            pending=r.disconnect_tasks.pop(i,None)
            if pending:pending.cancel()
            p.ws=ws
            if r.ranked:
                if not r.game:await start_rank(r)
                elif was_missing and not r.game.finished and all(x and x.ws for x in r.players):schedule_turn(r)
            await broadcast(r)
        while True:
            msg=await ws.receive_json()
            if not isinstance(msg,dict): continue
            async with r.lock:
                if r.players[i] is not p or p.ws is not ws:break
                try:
                    typ=msg.get('type')
                    if typ=='start' and r.ranked:
                        if not await start_rank(r):raise ValueError('Ranked needs four connected human players and available storage.')
                    elif typ=='start':
                        if i!=r.host or r.game: raise ValueError('Only the host can start a waiting room.')
                        for k,x in enumerate(r.players):
                            if x is None:r.players[k]=Player(robot_name(r.players),bot=True)
                        r.game=_jack_tutorials.start(r.kind) if r.tutorial else Game(r.kind,match_format=r.match_format,standard=True)
                        if not r.tutorial and not await asyncio.to_thread(_jack_matches.checkpoint,r):
                            r.game=None
                            raise ValueError("Match storage unavailable; try starting again.")
                        r.checkpoint_hands=0
                    elif typ=='move':
                        if not r.game: raise ValueError('Start the game first.')
                        if r.ranked and (r.game.finished or any(not x or not x.ws for x in r.players)):raise ValueError('Ranked match is paused or finished.')
                        if r.ranked and i==r.game.turn and r.deadline and time.time()>=r.deadline:
                            if not await rank_forfeit(r,i,'turn_timeout'):raise ValueError('Could not save timeout; retry shortly.')
                        elif r.tutorial:_jack_tutorials.advance(r.game,msg.get('action'))
                        elif i==r.game.turn and r.deadline and time.time()>=r.deadline:
                            timeout_move(r.game)
                        else:r.game.act(i,msg.get('action'))
                    elif typ=='tutorial_continue':
                        if not r.tutorial or i!=r.host or not r.game or r.game.turn==i:raise ValueError('No scripted bot move is ready.')
                        _jack_tutorials.advance(r.game)
                    elif typ=='chat':
                        text=str(msg.get('text','')).strip()[:240]
                        if text:r.chat.append(dict(name=p.name,text=text)); r.chat=r.chat[-40:]
                    elif typ=='leave':
                        if not await leave_seat(r,i):raise ValueError('Could not save the result yet; try again.')
                        await broadcast(r); break
                    else: raise ValueError('Unknown action.')
                    if typ in ('start','move'): schedule_turn(r)
                    await checkpoint_turn(r)
                    await broadcast(r)
                except ValueError as exc: await ws.send_json(dict(type='error',message=str(exc)))
    except (HTTPException,asyncio.TimeoutError):
        await ws.close(code=1008)
    except WebSocketDisconnect: pass
    finally:
        if r and p and p.ws is ws:
            async with r.lock:
                if r.players[i] is p and p.ws is ws:
                    await mark_disconnected(r,i,p)
                    await broadcast(r)



class RoomAction(Auth):
    message:dict
    revision:int

def room_state(r,i):
    return dict(type='state',code=r.code,kind=r.kind,difficulty=r.difficulty,public=r.public,seat=i,host=r.host,match_format=r.match_format,ranked=r.ranked,ranked_result=r.ranked_result,rank_reason=r.rank_reason,rank_paused=bool(r.ranked and r.game and not r.game.finished and any(not x or not x.ws for x in r.players)),revision=r.revision,
        players=[dict(name=x.name,bot=x.bot,online=bool(x.ws) or x.bot,avatar='🤖' if x.bot else getattr(x,'avatar',None)) if x else None for x in r.players],
        tutorial=_jack_tutorials.view(r.game) if r.tutorial and r.game else None,
        game=r.game.view(i) if r.game else None,deadline=r.deadline,chat=r.chat[-40:])

async def http_player(req,request):
    if not settings.serverless():raise HTTPException(409,'Use the local WebSocket transport.')
    _jack_accounts.check_origin(request)
    r=get_room(req.code);i=seat_for(r,req.token);p=r.players[i]
    if r.ranked or getattr(p,'account_id',None):
        a=await asyncio.to_thread(_jack_accounts.current,request)
        if getattr(p,'account_id',None)!=a['id']:raise HTTPException(403,'Not your table seat')
    return r,i,p

async def http_tick(r,i):
    # Presence and timers are epoch timestamps, not process-local monotonic clocks.
    now=time.time();p=r.players[i];was_missing=not p.ws
    p.ws=True;p.seen=now;r.touched=now
    if was_missing:r.revision+=1
    for j,other in enumerate(list(r.players)):
        if j==i or not other or other.bot:continue
        age=now-other.seen
        if other.ws and age>=30:
            other.ws=False;r.revision+=1
            if r.ranked and r.game and not r.game.finished:
                schedule_turn(r)
                try:await asyncio.to_thread(_rank.disconnect,r.ranked_id,j)
                except Exception as exc:print('Ranked disconnect record failed:',type(exc).__name__,flush=True)
        if age>=DISCONNECT_GRACE:
            if await leave_seat(r,j,'disconnect_timeout'):r.revision+=1
    if r.ranked:
        if not r.game:
            if await start_rank(r):r.revision+=1
            return
        if r.game.finished:
            await checkpoint_turn(r);return
        if any(not x or not x.ws for x in r.players):return
        if was_missing or not r.deadline:schedule_turn(r)
    g=r.game
    if not g or r.tutorial:return
    if g.finished:
        await checkpoint_turn(r);return
    if r.ranked and r.deadline and now>=r.deadline:
        if await rank_forfeit(r,g.turn,'turn_timeout'):r.revision+=1
    elif not r.ranked:
        if r.players[g.turn].bot and r.bot_due and now>=r.bot_due:
            g.act(g.turn,g.bot_action(g.turn,r.difficulty));r.revision+=1;schedule_turn(r)
        elif not r.players[g.turn].bot and r.deadline and now>=r.deadline:
            timeout_move(g);r.revision+=1;schedule_turn(r)
    await checkpoint_turn(r)

@app.post('/api/room/state')
async def http_state(req:Auth,request:Request):
    r,i,p=await http_player(req,request)
    await http_tick(r,i)
    return room_state(r,i)

@app.post('/api/room/action')
async def http_action(req:RoomAction,request:Request):
    r,i,p=await http_player(req,request)
    # Advance any expired turn before validating the requested move.
    await http_tick(r,i)
    msg=req.message;typ=msg.get('type')
    if typ=='leave':
        if not await leave_seat(r,i):raise HTTPException(503,'Could not save the result yet; retry.')
        return {'type':'left'}
    if typ in ('move','start','tutorial_continue') and req.revision!=r.revision:
        # Return refreshed state with a visible conflict instead of replaying a stale move.
        return dict(room_state(r,i),action_error='Table changed; choose your move again.')
    try:
        if typ=='start' and r.ranked:
            if not await start_rank(r):raise ValueError('Ranked requires four connected human players.')
        elif typ=='start':
            if i!=r.host or r.game:raise ValueError('Only the host can start a waiting room.')
            for k,x in enumerate(r.players):
                if x is None:r.players[k]=Player(robot_name(r.players),bot=True)
            r.game=_jack_tutorials.start(r.kind) if r.tutorial else Game(r.kind,match_format=r.match_format,standard=True)
            if not r.tutorial and not await asyncio.to_thread(_jack_matches.checkpoint,r):
                r.game=None;raise ValueError('Match storage unavailable; try starting again.')
            r.checkpoint_hands=0
        elif typ=='move':
            if not r.game:raise ValueError('Start the game first.')
            if r.ranked and (r.game.finished or any(not x or not x.ws for x in r.players)):raise ValueError('Ranked match is paused or finished.')
            if r.tutorial:_jack_tutorials.advance(r.game,msg.get('action'))
            else:r.game.act(i,msg.get('action'))
        elif typ=='tutorial_continue':
            if not r.tutorial or i!=r.host or not r.game or r.game.turn==i:raise ValueError('No scripted bot move is ready.')
            _jack_tutorials.advance(r.game)
        elif typ=='chat':
            _jack_accounts.rate('classic-chat:'+str(getattr(p,'account_id',None) or p.token),20,60)
            text=str(msg.get('text','')).strip()[:240]
            if text:r.chat.append(dict(name=p.name,text=text));r.chat=r.chat[-40:]
        else:raise ValueError('Unknown action.')
    except (ValueError,KeyError,TypeError,IndexError) as exc:
        return dict(room_state(r,i),action_error=str(exc)[:240])
    r.revision+=1
    if typ in ('start','move'):schedule_turn(r)
    await checkpoint_turn(r)
    return room_state(r,i)

def base_report(r,i):
    g=r.game; m=g.metrics[i]; won=i in g.winners
    lead="The match ended in a draw." if getattr(g,"draw",False) else 'You were among the winners.' if won else 'You finished the game; use this round as practice.'
    if g.kind in ('spades','euchre'):
        note=f'Your partner was already winning on {m["partner_already_winning"]} of your turns; you overtook them {m["overtakes_partner"]} times. Overtaking is sometimes necessary, so review the context rather than treating this as a mistake count.'
        lesson='Comparative advantage and vision: look for chances to preserve useful cards when your teammate is already in a strong position.'
    elif g.kind=='hearts':
        note=f'You captured {sum(h["tricks"][i] for h in g.hand_summaries) if g.hand_summaries else g.tricks[i]} tricks and finished with {g.points[i]} penalty points under this round’s scoring rules.'
        lesson='Knowledge: observe which cards have been played, then adapt as new information arrives.'
    else:
        note=f'You made {m["challenges"]} challenges, {m["successful_challenges"]} of which identified a bluff. Bluffing is part of this game, not a measure of real-life honesty.'
        lesson='Knowledge: distinguish evidence from assumptions before challenging a claim.'
    return f'{lead}\n\n{note}\n\n{lesson}\n\nNext round: choose one tactic to test, then reflect on its outcome.'

def match_evidence(g,i):
    summary=_jack_matches.summary(g,i)
    hands=summary.get('hand_summaries',[])
    if len(hands)>60:summary=dict(summary,hand_summaries=hands[:15]+hands[-45:],hand_summaries_omitted=len(hands)-60)
    # Spread pivotal events across the whole match, then include the latest public events.
    pivotal=[e for e in g.events if e['kind'] in ('bid','trump','challenge','hand_score','forfeit') or (e['kind']=='trick' and e.get('seat')==i)]
    if len(pivotal)>70:pivotal=[pivotal[j*(len(pivotal)-1)//69] for j in range(70)]
    events=sorted({e['seq']:e for e in pivotal+g.events[-30:]}.values(),key=lambda e:e['seq'])
    return summary,events

@app.post('/api/report')
async def report(req:Auth):
    r=get_room(req.code); i=seat_for(r,req.token)
    if r.tutorial or not r.game or not r.game.finished or getattr(r.game,'rank_void',False): raise HTTPException(409,'Finish a regular game first')
    if r.ranked and not r.ranked_result:raise HTTPException(503,'Ranked result is being saved')
    async with r.lock:
        if i in r.reports:return r.reports[i]
        await asyncio.to_thread(save_events,r)
        _jack_history_context = await asyncio.to_thread(_jack_history.context_for, r, i)
        text=_jack_history.baseline(base_report(r,i), _jack_history_context); source='Rule-based coach'
        key=settings.credential('gemini','GEMINI_API_KEY'); model=settings.credential('gemini','GEMINI_MODEL'); g=r.game
        key_decisions=[]; pbm_principles=[]; learning_goal=''; history_comparison=None; verified=False
        summary,evidence=match_evidence(g,i)
        match_tricks=[sum(h['tricks'][j] for h in g.hand_summaries) for j in range(4)] if g.hand_summaries else g.tricks
        evidence_text='\n'+RULE_INSTRUCTION+'\n'+RULES[g.kind]+'\nMATCH EVIDENCE: '+json.dumps(summary)
        # Keep the teammate's structured workflow input schema; history travels in baseline.
        payload={'inputData':{'roomCode':r.code,'gameKind':g.kind,'seat':i,
            'playerName':r.players[i].name if getattr(r.players[i],'account_id',None) else f'Seat {i+1}',
            'metrics':g.metrics[i],'points':g.points,'tricks':match_tricks,'winners':g.winners,
            'baseline':text+evidence_text,'fallbackEvents':evidence,'matchFormat':g.match_format,'matchSummary':summary}}
        # Mastra consumes the same account-scoped history as the Python coach.
        payload['inputData']['authenticatedHistory'] = dict(_jack_history_context,
            source='tiger_data' if os.getenv('DATABASE_URL') else 'sqlite')
        if getattr(r.players[i], 'account_id', None):
            payload['inputData']['accountKey'] = r.players[i].coach_profile_hash
        _jack_history.augment(payload,_jack_history_context)
        result=await _jack_bridge.workflow(payload)
        mastra_answer=None
        if result:
            raw=result['text']; text=raw[:3500]; mastra_answer=text
            key_decisions=result.get('keyDecisions',[]); pbm_principles=result.get('pbmPrinciples',[])
            learning_goal=result.get('learningGoal','') or ''; history_comparison=result.get('historyComparison')
            verified=bool(result.get('verified',False))
            if isinstance(learning_goal,str) and learning_goal and learning_goal.lower() not in text.lower():
                text=f'{text}\n\nSaved Learning Goal: {learning_goal}'[:3500]
            parts=['Mastra (4 Agents)']
            if result.get('historySource')=='tiger_data' or result.get('goalSaved'):parts.append('Tiger Data')
            if result.get('usedGemini'):parts.append('Gemini' + (' Verified' if verified else ''))
            # V2 voice cache includes an offset. Reuse only if the exact text is unchanged
            # and fits one voice chunk; otherwise generate on demand with V2 controls.
            if settings.enabled('elevenlabs') and result.get('audioGenerated') and isinstance(result.get('audioBase64'),str) and text==raw and len(text)<=3200:
                try:
                    audio=base64.b64decode(result['audioBase64'],validate=True)
                    if audio:r.audio[('report',i,0)]=audio;parts.append('ElevenLabs')
                except (ValueError,TypeError):pass
            source=' → '.join(parts)
        else:
            bridge_prompt='Give a concise card game reflection: observation, PBM connection and next experiment. Use only evidence, no personality claims. '+json.dumps(dict(game=g.kind,seat=i,metrics=g.metrics[i],points=g.points,tricks=match_tricks,winners=g.winners,events=evidence,baseline=text+evidence_text,match_summary=summary))+_jack_history.instruction(_jack_history_context)
            mastra_answer=await _jack_bridge.mastra(bridge_prompt)
            if mastra_answer:text=mastra_answer;source='Mastra'
        if not mastra_answer and key and model:
            prompt=('You are an educational card game coach. Give 3 short actionable paragraphs: observation, PBM connection, next-round experiment. Use only the supplied evidence; do not invent moves or infer personality, and distinguish game bluffing from real-life honesty. '
                    +json.dumps(dict(game=g.kind,seat=i,metrics=g.metrics[i],points=g.points,tricks=match_tricks,winners=g.winners,events=evidence,baseline=text+evidence_text,match_summary=summary)))
            try:
                async with httpx.AsyncClient(timeout=20) as c:
                    res=await c.post(f'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent',headers={'x-goog-api-key':key},json=_jack_history.augment({'contents':[{'parts':[{'text':prompt}]}]}, _jack_history_context)); res.raise_for_status()
                    answer=' '.join(p['text'] for p in res.json()['candidates'][0]['content']['parts'] if 'text' in p and not p.get('thought'))
                    if answer.strip():text=answer[:3500];source='Gemini (direct fallback)' if _jack_bridge.agent_url() or _jack_bridge.workflow_url() else 'Gemini'
            except Exception as exc: print('Gemini fallback:',type(exc).__name__)
        r.reports[i]=_jack_history.annotate(dict(text=text,source=source,metrics=g.metrics[i],won=i in g.winners,draw=g.draw,match_format=g.match_format,hands_completed=summary.get("hands_completed"),match_summary=summary,game=g.kind,room=r.code,keyDecisions=key_decisions,pbmPrinciples=pbm_principles,learningGoal=learning_goal,historyComparison=history_comparison,verified=verified), _jack_history_context)
        return r.reports[i]

@app.post('/api/ask-jack')
async def ask_jack(req:AskJack, request:Request):
    _jack_accounts.check_origin(request)
    account=await asyncio.to_thread(_jack_accounts.current,request,_jack_accounts.require_account())
    if account and await asyncio.to_thread(_rank.active,account['id']):raise HTTPException(403,'Ask Jack is paused during ranked matches. Coaching returns after the match.')
    _jack_accounts.rate('ask:'+str(request.client.host),20,600)
    msg=req.message.strip()
    if not 1<=len(msg)<=1000:raise HTTPException(400,'Enter a question of at most 1000 characters')
    identity=_jack_accounts.digest('account:'+account['id']) if account else None
    game=req.gameKind or ''; live=None
    r=ROOMS.get(req.code.strip().upper()) if req.code and req.token else None
    if r is not None:
        i=seat_for(r,req.token);p=r.players[i]
        if r.ranked and r.game and not r.game.finished:raise HTTPException(403,'Ask Jack is paused during ranked matches.')
        if account and getattr(p,'account_id',None)!=account['id']:raise HTTPException(403,'Not your room session')
        if not account:identity=getattr(p,'coach_profile_hash',None)
        game=r.kind
        if r.game:live=r.game.view(i)
    history=await asyncio.to_thread(_jack_bridge.profile_history,identity,game[:40] or None)
    if account:
        history['learning_journey']=await asyncio.to_thread(_jack_learning.coach_context,identity,game[:40])
    history['conversation_context']=[{'role':item['role'],'text':item['text'][:1600]} for item in req.conversation if item.get('role') in ('user','assistant') and item.get('text')]
    data=await _jack_bridge.ask(msg,game[:40],history,live=live)
    if data.get('source')!='Unavailable' and data.get('text'):
        now=time.monotonic()
        while spoken_replies and (len(spoken_replies)>=64 or next(iter(spoken_replies.values())).expires<=now):
            spoken_replies.popitem(last=False)
        reply_id=secrets.token_urlsafe(24)
        spoken_replies[reply_id]=SpokenReply(data['text'],account['id'] if account else None,now+1800)
        data['voiceId']=reply_id
    return dict(data,reply=data['text'],toolsUsed=data.get('toolsUsed',[]))

class ReplyVoice(BaseModel):
    reply_id:str

@app.post('/api/ask-jack/voice')
async def speak_reply(data:ReplyVoice,request:Request):
    _jack_accounts.check_origin(request)
    reply=spoken_replies.get(data.reply_id)
    if not reply or reply.expires<=time.monotonic():
        raise HTTPException(404,'This reply has expired.')
    if reply.owner or _jack_accounts.require_account():
        account=await asyncio.to_thread(_jack_accounts.current,request)
        if account['id']!=reply.owner: raise HTTPException(403,'This reply belongs to another player.')
    async with reply.lock:
        if reply.mp3 is None:
            _jack_accounts.rate('reply-voice:'+str(request.client.host),20,600)
            reply.mp3=await synthesize(reply.text)
    return Response(reply.mp3,media_type='audio/mpeg',headers={'Cache-Control':'no-store'})

@app.post('/api/voice')
async def voice(req:Voice):
    r=get_room(req.code); i=seat_for(r,req.token)
    if req.log:
        if not r.game:raise HTTPException(409,'No active game')
        end=req.end_event if req.end_event is not None else r.game.events[-1]['seq']
        if not 1<=end<=r.game.events[-1]['seq']:raise HTTPException(400,'Invalid log range')
        events=[e for e in r.game.events if max(1,end-399,req.event or 1)<=e['seq']<=end]
        text='\n'.join(e['text'] for e in events);cache_key=('log',i,end,req.event)
    elif req.event is None:
        if i not in r.reports: raise HTTPException(409,'Generate the report first')
        text=r.reports[i]['text']; cache_key=('report',i)
    else:
        if not r.game: raise HTTPException(409,'No active game')
        e=next((e for e in r.game.events if e['seq']==req.event),None)
        if not e: raise HTTPException(404,'Event not found')
        text=e['text'];cache_key=('event',req.event)
    if req.offset<0 or req.offset>=len(text):raise HTTPException(400,'Invalid reading position')
    cache_key=(*cache_key,req.offset)
    remaining=text[req.offset:];chunk=remaining[:3200]
    if len(remaining)>3200 and ' ' in chunk:chunk=chunk.rsplit(' ',1)[0]
    next_offset=req.offset+len(chunk)
    headers={'X-Jack-Next-Offset':str(next_offset if next_offset<len(text) else -1)}
    async with r.lock:
        if cache_key in r.audio:return Response(r.audio[cache_key],media_type='audio/mpeg',headers=headers)
        if r.voice_calls.get(i,0)>=25:raise HTTPException(429,'Voice demo limit reached for this room')
        r.voice_calls[i]=r.voice_calls.get(i,0)+1
    try:
        mp3=await synthesize(chunk)
    except HTTPException:
        async with r.lock: r.voice_calls[i]-=1
        raise
    r.audio[cache_key]=mp3
    return Response(mp3,media_type='audio/mpeg',headers=headers)

from .achievements import build_achievement_router
app.include_router(build_achievement_router(get_room, seat_for))

@app.post('/api/jack/invite')
async def jack_invite(data:_jack_accounts.InviteRequest, request:Request):
    _jack_accounts.check_origin(request);a=await asyncio.to_thread(_jack_accounts.current,request)
    r=get_room(data.code);i=seat_for(r,data.token)
    if r.ranked:raise HTTPException(409,'Ranked seats are assigned by matchmaking')
    async with r.lock:
        if getattr(r.players[i],'account_id',None)!=a['id']:raise HTTPException(403,'Not your room session')
        return await asyncio.to_thread(_jack_accounts.send_invite,a,data,r)

app.include_router(_jack_accounts.router)
app.include_router(_jack_learning.router)
from .expansion.api import router as expansion_router
app.include_router(expansion_router)

# Read-only connectivity probe; never returns credentials or database rows.
_ready_cache=(0,None)
@app.get('/api/ready')
def readiness():
    global _ready_cache
    now=time.monotonic()
    until,data=_ready_cache
    if data is None or until<=now:
        from . import serverless_state
        db_ok=redis_ok=False
        try:
            if os.getenv('DATABASE_URL'):
                with _jack_history.database() as (db,ph):
                    db_ok=db.execute('SELECT 1').fetchone()[0]==1
        except Exception:pass
        try:
            if settings.redis_ready():redis_ok=serverless_state.command('PING')=='PONG'
        except Exception:pass
        data={'ready':db_ok and redis_ok,'postgresql':db_ok,'redis':redis_ok}
        _ready_cache=(now+30,data)
    from fastapi.responses import JSONResponse
    return JSONResponse(data,status_code=200 if data['ready'] else 503,headers={'Cache-Control':'no-store'})

app.mount('/',StaticFiles(directory=ROOT/'frontend',html=True),name='frontend')
