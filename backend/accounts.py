"""Same-origin account sessions with server-side identity; no password or session token exposed to the coach."""
import base64, hashlib, hmac, os, re, secrets, sqlite3, time, threading
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel
from . import coach_history as h, coach_bridge, settings

router=APIRouter(prefix='/api/jack')
COOKIE='jack_account_session'
lock=threading.Lock(); limits={}
def rate(key, n, seconds):
    if settings.serverless():
        from .serverless_state import rate_limit, StateUnavailable
        try:allowed=rate_limit(key,n,seconds)
        except StateUnavailable:raise HTTPException(503,'Rate limiter unavailable; try later') from None
        if not allowed:raise HTTPException(429,'Too many attempts; try later')
        return
    now=time.monotonic()
    with lock:
        if len(limits)>10000:
            for k,(t,_) in list(limits.items()):
                if now-t>3600:limits.pop(k,None)
            if len(limits)>10000:raise HTTPException(429,'Server busy; try later')
        t,c=limits.get(key,(now,0))
        if now-t>=seconds:t,c=now,0
        if c>=n:raise HTTPException(429,'Too many attempts; try later')
        limits[key]=(t,c+1)

def schema(db):
    db.execute('CREATE TABLE IF NOT EXISTS jack_accounts (id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT UNIQUE NOT NULL, email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, avatar TEXT NOT NULL, created DOUBLE PRECISION NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS jack_sessions (token_hash TEXT PRIMARY KEY, account_id TEXT NOT NULL, expires DOUBLE PRECISION NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS jack_invites (id TEXT PRIMARY KEY, sender TEXT NOT NULL, target TEXT NOT NULL, room TEXT NOT NULL, game TEXT NOT NULL, expires DOUBLE PRECISION NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS jack_contacts (owner TEXT NOT NULL, target TEXT NOT NULL, relation TEXT NOT NULL, PRIMARY KEY(owner,target))')

def digest(s):return hashlib.sha256(s.encode()).hexdigest()
def password_hash(s,salt=None):
    salt=salt or secrets.token_hex(16)
    return salt+':'+hashlib.scrypt(s.encode(),salt=bytes.fromhex(salt),n=16384,r=8,p=1,dklen=32).hex()
def public(row):return dict(id=row[0],name=row[1],avatar=row[2],created=row[3])
def require_account():return os.getenv('JACK_REQUIRE_ACCOUNT','0')=='1'
def check_origin(req):
    origin=req.headers.get('origin')
    if origin and origin not in settings.origins():raise HTTPException(403,'Origin not allowed')
def current(req,required=True):
    token=req.cookies.get(COOKIE,'')
    if token and len(token)<=100:
        with h.database() as (db,p):
            schema(db)
            row=db.execute(f'SELECT a.id,a.name,a.avatar,a.created FROM jack_accounts a JOIN jack_sessions s ON a.id=s.account_id WHERE s.token_hash={p} AND s.expires>{p}',(digest(token),time.time())).fetchone()
        if row:return public(row)
    if required:raise HTTPException(401,'Sign in to your account first')
    return None

def issue(db,p,resp,uid):
    token=secrets.token_urlsafe(32);db.execute(f'DELETE FROM jack_sessions WHERE expires<{p}',(time.time(),));db.execute('INSERT INTO jack_sessions VALUES ('+','.join([p]*3)+')',(digest(token),uid,time.time()+7*86400))
    resp.set_cookie(COOKIE,token,max_age=7*86400,httponly=True,secure=os.getenv('JACK_SECURE_COOKIE','1')=='1',samesite='lax',path='/')
class Credentials(BaseModel):
    name:str='';email:str;password:str
class Avatar(BaseModel):avatar:str
class DisplayName(BaseModel):name:str
class Relation(BaseModel):target:str;relation:str
class Question(BaseModel):question:str;game:str='';coach_identity:str=''
@router.get('/session')
def session(req:Request):return {'required':require_account(),'account':current(req,False)}
@router.post('/register')
def register(data:Credentials,req:Request,resp:Response):
    check_origin(req);rate('register:'+str(req.client.host),8,900)
    name=data.name.strip();email=data.email.strip().lower()
    if not re.fullmatch(r'[A-Za-z0-9_ -]{3,25}',name) or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',email) or len(email)>254 or not 10<=len(data.password)<=128:raise HTTPException(400,'Use a 3–25 character name, valid email, and password of 10–128 characters')
    uid=secrets.token_hex(32);created=time.time();pw=password_hash(data.password)
    with h.database() as (db,p):
        schema(db)
        if db.execute(f'SELECT id FROM jack_accounts WHERE name_key={p} OR email={p}',(name.lower(),email)).fetchone():raise HTTPException(409,'Name or email already registered')
        cur=db.execute('INSERT INTO jack_accounts VALUES ('+','.join([p]*7)+') ON CONFLICT DO NOTHING',(uid,name,name.lower(),email,pw,'♠',created))
        if cur.rowcount!=1:raise HTTPException(409,'Name or email already registered')
        issue(db,p,resp,uid)
    return {'account':public((uid,name,'♠',created))}
@router.post('/login')
def login(data:Credentials,req:Request,resp:Response):
    check_origin(req);rate('login:'+str(req.client.host),15,900)
    if len(data.password)>128:raise HTTPException(401,'Incorrect email or password')
    with h.database() as (db,p):
        schema(db);row=db.execute(f'SELECT id,name,avatar,created,password_hash FROM jack_accounts WHERE email={p}',(data.email.strip().lower(),)).fetchone()
        expected=row[4] if row else '0'*32+':'+'0'*64
        valid=hmac.compare_digest(password_hash(data.password,expected.split(':')[0]),expected)
        if not row or not valid:raise HTTPException(401,'Incorrect email or password')
        issue(db,p,resp,row[0]);return {'account':public(row)}
@router.post('/logout')
def logout(req:Request,resp:Response):
    check_origin(req)
    with h.database() as (db,p):
        schema(db);db.execute(f'DELETE FROM jack_sessions WHERE token_hash={p}',(digest(req.cookies.get(COOKIE,'')),))
    resp.delete_cookie(COOKIE,path='/');return {'ok':True}
@router.post('/name')
def rename(data:DisplayName,req:Request):
    check_origin(req)
    account=current(req)
    name=data.name.strip()
    if not re.fullmatch(r'[A-Za-z0-9_ -]{3,25}',name):
        raise HTTPException(400,'Use 3–25 letters, numbers, spaces, underscores or hyphens.')
    try:
        with h.database() as (db,p):
            db.execute(f'UPDATE jack_accounts SET name={p}, name_key={p} WHERE id={p}',(name,name.lower(),account['id']))
    except Exception as exc:
        if isinstance(exc,sqlite3.IntegrityError) or getattr(exc,'sqlstate',None)=='23505':
            raise HTTPException(409,'That display name is taken.') from exc
        raise
    return {'account':dict(account,name=name)}

@router.post('/avatar')
def avatar(data:Avatar,req:Request):
    check_origin(req);a=current(req);v=data.avatar
    if v not in ['♠','♥','♣','♦','👑','🃏']:
        match=re.fullmatch(r'data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)',v)
        if not match or len(v)>180000:raise HTTPException(400,'Use a small PNG, JPEG or WebP avatar')
        try:raw=base64.b64decode(match.group(2),validate=True)
        except ValueError:raise HTTPException(400,'Invalid avatar')
        if not (raw.startswith(b'\x89PNG\r\n\x1a\n') or raw.startswith(b'\xff\xd8\xff') or (raw.startswith(b'RIFF') and raw[8:12]==b'WEBP')):raise HTTPException(400,'Invalid image')
    with h.database() as (db,p):db.execute(f'UPDATE jack_accounts SET avatar={p} WHERE id={p}',(v,a['id']))
    return {'avatar':v}
@router.get('/people')
def people(req:Request,q:str='',friends:bool=False):
    a=current(req);q=q.strip().lower()[:25]
    with h.database() as (db,p):
        schema(db);rows=db.execute(f'SELECT a.id,a.name,a.avatar,a.created,COALESCE(c.relation,\'\') FROM jack_accounts a LEFT JOIN jack_contacts c ON c.target=a.id AND c.owner={p} WHERE a.id<>{p} AND a.name_key LIKE {p} '+("AND c.relation='friend' " if friends else '')+'ORDER BY a.name_key LIMIT 100',(a['id'],a['id'],'%'+q.replace('%','').replace('_','')+'%')).fetchall()
    return {'people':[dict(public(r),relation=r[4]) for r in rows]}
@router.post('/relation')
def relation(data:Relation,req:Request):
    check_origin(req);a=current(req)
    if data.target==a['id'] or data.relation not in ('friend','blocked',''):raise HTTPException(400,'Invalid relationship')
    with h.database() as (db,p):
        if not db.execute(f'SELECT id FROM jack_accounts WHERE id={p}',(data.target,)).fetchone():raise HTTPException(404,'Player not found')
        db.execute(f'DELETE FROM jack_contacts WHERE owner={p} AND target={p}',(a['id'],data.target))
        if data.relation:db.execute('INSERT INTO jack_contacts VALUES ('+','.join([p]*3)+')',(a['id'],data.target,data.relation))
    return {'ok':True}
def blocked(a,room):
    if not a:return False
    others=[getattr(p,'account_id',None) for p in room.players if p and not p.bot]
    with h.database() as (db,p):
        for other in filter(None,others):
            if db.execute(f"SELECT 1 FROM jack_contacts WHERE relation='blocked' AND ((owner={p} AND target={p}) OR (owner={p} AND target={p}))",(a['id'],other,other,a['id'])).fetchone():return True
    return False
@router.get('/stats')
def stats(req:Request):return coach_bridge.profile_history(digest('account:'+current(req)['id']),include_room=True)
@router.post('/ask')
async def ask(data:Question,req:Request):
    import asyncio
    check_origin(req);a=await asyncio.to_thread(current,req,require_account())
    from . import ranked
    if a and await asyncio.to_thread(ranked.active,a['id']):raise HTTPException(403,'Ask Jack is paused during ranked matches.')
    identity=digest('account:'+a['id']) if a else digest(data.coach_identity) if re.fullmatch(r'[0-9a-f]{64}',data.coach_identity) else None
    rate('ask:'+str(req.client.host),20,600)
    if not 1<=len(data.question.strip())<=1000:raise HTTPException(400,'Enter a question of at most 1000 characters')
    history=await asyncio.to_thread(coach_bridge.profile_history,identity,data.game[:40] or None)
    return await coach_bridge.ask(data.question,data.game[:40],history)

class InviteRequest(BaseModel):
    target:str;code:str;token:str
class Dismiss(BaseModel):id:str

def send_invite(account, data, room):
    if room.tutorial or room.game:raise HTTPException(409,'Invite players while the table is waiting')
    if data.target==account['id']:raise HTTPException(400,'Cannot invite yourself')
    rate('invite:'+account['id'],20,300)
    with h.database() as (db,p):
        schema(db)
        if not db.execute(f"SELECT 1 FROM jack_contacts WHERE owner={p} AND target={p} AND relation='friend'",(account['id'],data.target)).fetchone():raise HTTPException(403,'Invite a saved friend')
        if db.execute(f"SELECT 1 FROM jack_contacts WHERE relation='blocked' AND ((owner={p} AND target={p}) OR (owner={p} AND target={p}))",(account['id'],data.target,data.target,account['id'])).fetchone():raise HTTPException(409,'Invitation unavailable')
        db.execute(f'DELETE FROM jack_invites WHERE expires<{p} OR (sender={p} AND target={p} AND room={p})',(time.time(),account['id'],data.target,room.code))
        db.execute('INSERT INTO jack_invites VALUES ('+','.join([p]*6)+')',(secrets.token_hex(16),account['id'],data.target,room.code,room.kind,time.time()+60))
    return {'ok':True}
@router.get('/invites')
def invites(req:Request):
    a=current(req)
    with h.database() as (db,p):
        schema(db)
        rows=db.execute(f"SELECT i.id,a.name,i.room,i.game,i.expires FROM jack_invites i JOIN jack_accounts a ON i.sender=a.id WHERE i.target={p} AND i.expires>{p} AND NOT EXISTS (SELECT 1 FROM jack_contacts c WHERE c.relation='blocked' AND ((c.owner=i.sender AND c.target=i.target) OR (c.owner=i.target AND c.target=i.sender))) ORDER BY i.expires DESC LIMIT 10",(a['id'],time.time())).fetchall()
    return {'invites':[dict(id=i,sender=name,room=room,game=game,expires=expires) for i,name,room,game,expires in rows]}
@router.post('/dismiss-invite')
def dismiss(data:Dismiss,req:Request):
    check_origin(req);a=current(req)
    with h.database() as (db,p):db.execute(f'DELETE FROM jack_invites WHERE id={p} AND target={p}',(data.id,a['id']))
    return {'ok':True}
