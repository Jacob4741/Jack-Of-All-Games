"""Request-scoped authoritative room state for Vercel.

Redis stores private snapshots, not browser-visible objects. The codec only reconstructs
explicitly registered game/room classes; no pickle, eval or arbitrary imports.
A short global transaction lease serializes lobby and room operations across workers.
Room requests load only the addressed room(s), lobby requests load the registry.
This is intentionally a small-traffic implementation, not a high-throughput cluster.
"""
import asyncio, base64, json, os, random, re, secrets, time, zlib
from collections import Counter, defaultdict, deque
from collections.abc import MutableMapping
from contextvars import ContextVar
from functools import lru_cache
import httpx
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from . import settings

_context=ContextVar('jack_room_snapshot',default=None)
class StateUnavailable(RuntimeError):pass

class RoomMap(MutableMapping):
    def __init__(self,family):
        self.family=family;self.local={}
    def _mapping(self):
        scope=_context.get()
        if scope is not None:return scope[self.family]
        if settings.serverless():raise StateUnavailable('Persistent room transaction required.')
        return self.local
    def __getitem__(self,k):return self._mapping()[k]
    def __setitem__(self,k,v):self._mapping()[k]=v
    def __delitem__(self,k):del self._mapping()[k]
    def __iter__(self):return iter(self._mapping())
    def __len__(self):return len(self._mapping())

@lru_cache(maxsize=1)
def classes():
    from . import main
    from .games import Game
    from .expansion import REGISTRY
    from .expansion import api
    from .community_engine import CommunityGame, Spec
    types=[main.Room,main.Player,Game,api.Room,api.Seat,CommunityGame,Spec,*[v[0] for v in REGISTRY.values()]]
    return {c.__module__+'.'+c.__name__:c for c in types}

def pack(x):
    if x is None or type(x) in (str,int,float,bool):return x
    if isinstance(x,random.Random):return {'t':'rng','v':pack(x.getstate())}
    if type(x) is bytes:return {'t':'bytes','v':base64.b64encode(x).decode('ascii')}
    if type(x) is list:return [pack(v) for v in x]
    if type(x) in (tuple,set,frozenset,deque):
        return {'t':type(x).__name__,'v':[pack(v) for v in x],**({'maxlen':x.maxlen} if type(x) is deque else {})}
    if type(x) in (dict,Counter,defaultdict):
        out={'t':type(x).__name__,'v':[[pack(k),pack(v)] for k,v in x.items()]}
        if type(x) is defaultdict:
            factory=x.default_factory
            if factory not in (None,int,list,dict,set):raise StateUnavailable('Unsupported collection factory')
            out['factory']=factory.__name__ if factory else None
        return out
    label=type(x).__module__+'.'+type(x).__name__
    if label not in classes():raise StateUnavailable('Unsupported game state type: '+label)
    if hasattr(x,'model_dump'):return {'t':'model','c':label,'v':pack(x.model_dump())}
    attrs=dict(vars(x))
    if label=='backend.main.Room':
        for k in ('lock','bot_task','disconnect_tasks','rank_retry'):attrs.pop(k,None)
    if label=='backend.main.Player':attrs['ws']=bool(attrs.get('ws'))
    return {'t':'object','c':label,'v':pack(attrs)}

def unpack(x):
    if x is None or type(x) in (str,int,float,bool):return x
    if isinstance(x,list):return [unpack(v) for v in x]
    t=x['t'];v=x['v']
    if t=='rng':
        r=random.Random();r.setstate(unpack(v));return r
    if t=='bytes':return base64.b64decode(v,validate=True)
    if t in ('tuple','set','frozenset','deque'):
        values=[unpack(a) for a in v]
        return deque(values,maxlen=x.get('maxlen')) if t=='deque' else {'tuple':tuple,'set':set,'frozenset':frozenset}[t](values)
    if t in ('dict','Counter','defaultdict'):
        out={unpack(k):unpack(a) for k,a in v}
        if t=='Counter':return Counter(out)
        if t=='defaultdict':return defaultdict({None:None,'int':int,'list':list,'dict':dict,'set':set}[x.get('factory')],out)
        return out
    if t not in ('object','model') or x['c'] not in classes():raise StateUnavailable('Unknown snapshot type')
    cls=classes()[x['c']];attrs=unpack(v)
    if t=='model':return cls.model_validate(attrs)
    if any(not isinstance(k,str) or k.startswith('__') for k in attrs):raise StateUnavailable('Invalid snapshot attributes')
    obj=cls.__new__(cls);vars(obj).update(attrs)
    if x['c']=='backend.main.Room':
        obj.lock=asyncio.Lock();obj.bot_task=None;obj.disconnect_tasks={};obj.rank_retry=None
    return obj

def encode(room):
    raw=json.dumps({'version':1,'room':pack(room)},separators=(',',':'),allow_nan=False).encode()
    if len(raw)>16_000_000:raise StateUnavailable('Room reached the snapshot size limit.')
    blob=base64.b64encode(zlib.compress(raw,3)).decode('ascii')
    if len(blob)>1_000_000:raise StateUnavailable('Room reached the compressed snapshot size limit.')
    return blob

def decode(blob):
    if not isinstance(blob,str) or len(blob)>1_000_000:raise StateUnavailable('Invalid snapshot size')
    d=zlib.decompressobj();raw=d.decompress(base64.b64decode(blob,validate=True),16_000_001)
    if len(raw)>16_000_000 or not d.eof or d.unused_data:raise StateUnavailable('Invalid compressed snapshot')
    data=json.loads(raw)
    if data['version']!=1:raise StateUnavailable('Unsupported snapshot version')
    return unpack(data['room'])

ACQUIRE="""
if not redis.call('SET',KEYS[1],ARGV[1],'NX','PX',ARGV[2]) then return {'busy'} end
local out={'ok'}
if ARGV[3]=='all' then
 local rows=redis.call('HGETALL',KEYS[2])
 for i=1,#rows do out[#out+1]=rows[i] end
else
 for i=4,#ARGV do
  local v=redis.call('HGET',KEYS[2],ARGV[i])
  if v then out[#out+1]=ARGV[i];out[#out+1]=v end
 end
end
return out
"""
COMMIT="""
if redis.call('GET',KEYS[1])~=ARGV[1] then return 0 end
for i=2,#ARGV,3 do
 if ARGV[i]=='set' then redis.call('HSET',KEYS[2],ARGV[i+1],ARGV[i+2])
 else redis.call('HDEL',KEYS[2],ARGV[i+1]) end
end
redis.call('DEL',KEYS[1])
return 1
"""
RELEASE="""
if redis.call('GET',KEYS[1])==ARGV[1] then return redis.call('DEL',KEYS[1]) end
return 0
"""
RATE="""
local n=redis.call('INCR',KEYS[1])
if n==1 then redis.call('EXPIRE',KEYS[1],ARGV[1]) end
return n
"""
def namespace():
    n=os.getenv('JACK_STATE_NAMESPACE','jack-v180')
    if not re.fullmatch('[a-zA-Z0-9:_-]{1,64}',n):raise StateUnavailable('Invalid room namespace')
    return n
def command(*args):
    url=os.getenv('UPSTASH_REDIS_REST_URL','').rstrip('/')
    token=os.getenv('UPSTASH_REDIS_REST_TOKEN','')
    if not url.startswith('https://') or not token:raise StateUnavailable('Configure Upstash Redis before hosting multiplayer.')
    try:
        response=httpx.post(url,json=list(args),headers={'Authorization':'Bearer '+token},timeout=5)
        response.raise_for_status();data=response.json()
        if 'error' in data:raise StateUnavailable('Redis rejected the operation.')
        return data['result']
    except (httpx.HTTPError,ValueError,KeyError) as exc:
        raise StateUnavailable('Persistent room storage unavailable.') from exc

def rate_limit(key,n,seconds):
    import hashlib
    k=namespace()+':rate:'+hashlib.sha256(key.encode()).hexdigest()
    return int(command('EVAL',RATE,1,k,seconds))<=n

def lock_keys():
    prefix=namespace()+':rooms'
    return prefix+':lock',prefix+':state'

def acquire(fields):
    token=secrets.token_urlsafe(24);lock,store=lock_keys();until=time.monotonic()+2
    while True:
        result=command('EVAL',ACQUIRE,2,lock,store,token,90000,'all' if fields is None else 'fields',*(fields or []))
        if result and result[0]=='ok':
            old=dict(zip(result[1::2],result[2::2]))
            return token,old
        if time.monotonic()>=until:raise StateUnavailable('Table busy; retry shortly.')
        time.sleep(.15)

def release(token):
    try:command('EVAL',RELEASE,1,lock_keys()[0],token)
    except StateUnavailable:pass

def commit(token,old,scope):
    new={family+':'+code:encode(room) for family,rooms in scope.items() for code,room in rooms.items()}
    ops=[]
    for key,value in new.items():
        if old.get(key)!=value:ops.extend(('set',key,value))
    for key in old.keys()-new.keys():ops.extend(('del',key,''))
    lock,store=lock_keys()
    if command('EVAL',COMMIT,2,lock,store,token,*ops)!=1:raise StateUnavailable('Room transaction expired; reload the table.')

def route_scope(path,method,body):
    # Only stateful room endpoints acquire Redis; account/history/catalog reads remain SQL-only.
    if path in ('/api/create','/api/match','/api/ranked/match','/api/expansion/create','/api/expansion/match'):return True,None
    prefix='/api/expansion/state/'
    spectate='/api/jack/spectate/'
    family='classic';code=None
    if path.startswith(prefix):family='expansion';code=path[len(prefix):]
    elif path.startswith(spectate):family='both';code=path[len(spectate):]
    elif path in ('/api/expansion/join','/api/expansion/start','/api/expansion/move','/api/expansion/chat','/api/expansion/leave','/api/expansion/voice'):
        family='expansion';code=body.get('code')
    elif path in ('/api/join','/api/room/state','/api/room/action','/api/report','/api/voice','/api/jack/invite','/api/achievements/preview','/api/achievements/claim','/api/ask-jack'):
        code=body.get('code')
        if path=='/api/ask-jack' and not code:return False,None
    else:return False,None
    code=str(code or '').upper().strip()
    if not re.fullmatch('[A-F0-9]{6}',code):return True,[]
    return True,[f+':'+code for f in ('classic','expansion')] if family=='both' else [family+':'+code]

class StateMiddleware(BaseHTTPMiddleware):
    async def dispatch(self,request,call_next):
        if not settings.serverless() or not request.url.path.startswith('/api/'):return await call_next(request)
        path=request.url.path.rstrip('/')
        body={}
        # Starlette caches request.body() and replays it to the route.
        if request.method=='POST':
            try:
                raw=await request.body()
                if len(raw)>256_000:return JSONResponse({'detail':'Request too large'},status_code=413)
                parsed=json.loads(raw or b'{}')
                if isinstance(parsed,dict):body=parsed
            except (ValueError,UnicodeError):pass
        needed,fields=route_scope(path,request.method,body)
        if not needed:return await call_next(request)
        token=None;marker=None
        try:
            token,old=await asyncio.to_thread(acquire,fields)
            scope={'classic':{},'expansion':{}}
            for key,value in old.items():
                family,code=key.split(':',1);scope[family][code]=decode(value)
            marker=_context.set(scope)
            response=await call_next(request)
            # Expected 4xx can legitimately update presence; do not publish unexpected errors.
            if response.status_code<500:
                await asyncio.to_thread(commit,token,old,scope);token=None
            return response
        except (StateUnavailable,ValueError,KeyError,TypeError) as exc:
            # No state contents or credentials in logs.
            print('ROOM_STATE error:',type(exc).__name__,flush=True)
            return JSONResponse({'detail':'Multiplayer state unavailable. Retry shortly.'},status_code=503,headers={'Retry-After':'2'})
        finally:
            if marker is not None:_context.reset(marker)
            if token is not None:await asyncio.to_thread(release,token)
