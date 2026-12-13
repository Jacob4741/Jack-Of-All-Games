"""Private revisioned drafts and public immutable community game definitions."""
import asyncio, json, os, secrets, time
import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from . import accounts, coach_history as h, coach_bridge, settings
from .community_engine import Spec, rules, simulate, CommunityGame
router=APIRouter(prefix='/api/community')

def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS jack_community_games (
       id TEXT PRIMARY KEY, owner TEXT NOT NULL, creator TEXT NOT NULL,
       spec TEXT NOT NULL, status TEXT NOT NULL, revision INTEGER NOT NULL,
       created DOUBLE PRECISION NOT NULL, updated DOUBLE PRECISION NOT NULL)""")
    db.execute('CREATE INDEX IF NOT EXISTS jack_community_catalog ON jack_community_games(status,updated DESC,id)')
def public(row):
    gid,creator,raw,revision=row
    s=Spec.model_validate_json(raw)
    return dict(id='community-'+gid,name=s.name,creator=creator,revision=revision,counts=[s.players],
                summary=s.description,category='Trick taking' if s.archetype=='trick_taking' else 'Shedding',
                archetype=s.archetype,teams=s.teams,rules=rules(s),implementation='Community rules · casual only',spec=s.model_dump())
def resolve(kind):
    if not kind.startswith('community-') or len(kind)!=34:return None
    with h.database() as (db,p):
        schema(db)
        row=db.execute(f"SELECT id,creator,spec,revision FROM jack_community_games WHERE id={p} AND status='published'",(kind[10:],)).fetchone()
        return public(row) if row else None
def draft_preview(game):
    # A separate deterministic example deal; never expose a real room's hidden cards.
    g=CommunityGame(game['spec'],170)
    return dict(game,preview={'hand':g.hands[0][:],'counts':[len(x) for x in g.hands],
                'discard':g.discard[-1] if g.discard else None,'stock':len(g.stock),'phase':g.phase,'trump':g.trump})
@router.get('/catalog')
def catalog(offset:int=0,q:str='',archetype:str=''):
    offset=max(0,min(offset,10000));q=q.strip().lower()[:100].replace('%','').replace('_','')
    with h.database() as (db,p):
        schema(db)
        where="status='published'";args=[]
        if q:
            where+=f' AND (lower(spec) LIKE {p} OR lower(creator) LIKE {p})';args.extend(['%'+q+'%']*2)
        if archetype in ('trick_taking','shedding'):
            # Spec JSON is validated on write; use native JSON extraction on either DB.
            expr="json_extract(spec,'$.archetype')" if p=='?' else "(spec::jsonb->>'archetype')"
            where+=f' AND {expr}={p}';args.append(archetype)
        args.append(offset)
        rows=db.execute(f"SELECT id,creator,spec,revision FROM jack_community_games WHERE {where} ORDER BY updated DESC,id LIMIT 51 OFFSET {p}",args).fetchall()
    return {'games':[public(r) for r in rows[:50]],'more':len(rows)>50}
@router.get('/drafts')
def drafts(req:Request):
    a=accounts.current(req)
    with h.database() as (db,p):
        schema(db)
        rows=db.execute(f"SELECT id,creator,spec,revision FROM jack_community_games WHERE owner={p} AND status='draft' ORDER BY updated DESC LIMIT 25",(a['id'],)).fetchall()
    return {'games':[draft_preview(public(r)) for r in rows]}

class Design(BaseModel):
    title:str=Field(min_length=2,max_length=60)
    players:int=Field(ge=2,le=6)
    description:str=Field(min_length=4,max_length=2500)
    draft_id:str|None=Field(default=None,max_length=34,pattern=r'^community-[0-9a-f]{24}$')
    revision:int=Field(default=0,ge=0)
class Publish(BaseModel):
    id:str=Field(pattern=r'^community-[0-9a-f]{24}$')
    revision:int=Field(ge=1)

def previous(a,b):
    if not b.draft_id:return None
    with h.database() as (db,p):
        schema(db)
        row=db.execute(f"SELECT spec,revision FROM jack_community_games WHERE id={p} AND owner={p} AND status='draft'",(b.draft_id[10:],a['id'])).fetchone()
    if not row:raise HTTPException(404,'Draft not found')
    if row[1]!=b.revision:raise HTTPException(409,'Draft changed; reopen it')
    return json.loads(row[0])
async def generate(b,old):
    if not settings.enabled('mastra') or not settings.enabled('gemini'):raise HTTPException(503,'AI game generation is disabled. Use the manual game designer.')
    base=os.getenv('MASTRA_URL','').strip().rstrip('/')
    url=os.getenv('JACK_MASTRA_BUILDER_URL','').strip() or (base+'/api/agents/gameBuilderAgent/generate' if base else '')
    if not url:raise HTTPException(503,'Mastra game builder is not configured')
    prompt=json.dumps({'title':b.title,'players':b.players,'request':b.description,'previous_spec':old,'schema':Spec.model_json_schema()})
    try:
        async with httpx.AsyncClient(timeout=45) as c:
            res=await c.post(url,headers=coach_bridge.headers(),json={'messages':[{'role':'user','content':prompt}],'maxSteps':3})
            res.raise_for_status();raw=res.json()['text'].strip()
        if raw.startswith('~~~') or raw.startswith(chr(96)*3):raw=raw.split('\n',1)[1].rsplit(raw[:3],1)[0]
        result=json.loads(raw)
        if result.get('spec') is None:return None,str(result.get('reply','This design is not supported.'))[:1000]
        spec=Spec.model_validate({**result['spec'],'name':b.title,'players':b.players})
        return spec,str(result.get('reply','Review the implemented rules.'))[:1000]
    except Exception as exc:
        print('Community builder failed:',type(exc).__name__,flush=True)
        raise HTTPException(502,'Game builder could not produce valid rules. Try describing a simpler trick-taking or shedding game.') from None

def save(a,b,spec):
    now=time.time();raw=spec.model_dump_json()
    with h.database() as (db,p):
        schema(db)
        if b.draft_id:
            gid=b.draft_id[10:]
            cur=db.execute(f"UPDATE jack_community_games SET spec={p},revision=revision+1,updated={p} WHERE id={p} AND owner={p} AND status='draft' AND revision={p}",(raw,now,gid,a['id'],b.revision))
            if cur.rowcount!=1:raise HTTPException(409,'Draft changed; reopen it')
            rev=b.revision+1
        else:
            if db.execute(f'SELECT COUNT(*) FROM jack_community_games WHERE owner={p}',(a['id'],)).fetchone()[0]>=25:raise HTTPException(429,'Maximum 25 community designs per account')
            gid=secrets.token_hex(12);rev=1
            db.execute('INSERT INTO jack_community_games (id,owner,creator,spec,status,revision,created,updated) VALUES ('+','.join([p]*8)+')',(gid,a['id'],a['name'],raw,'draft',rev,now,now))
    return public((gid,a['name'],raw,rev))

@router.post('/design')
async def design(b:Design,req:Request):
    accounts.check_origin(req);a=await asyncio.to_thread(accounts.current,req)
    accounts.rate('community-design:'+a['id'],10,600);accounts.rate('community-design-global',60,600)
    old=await asyncio.to_thread(previous,a,b)
    spec,reply=await generate(b,old)
    if spec is None:return {'game':None,'reply':reply}
    try:result=await asyncio.to_thread(simulate,spec.model_dump())
    except ValueError:raise HTTPException(422,'Design did not pass simulation') from None
    game=await asyncio.to_thread(save,a,b,spec)
    return {'game':draft_preview(game),'reply':reply,'simulation':result,'source':'Mastra'}

class ManualDesign(BaseModel):
    spec:Spec
    draft_id:str|None=Field(default=None,max_length=34,pattern=r'^community-[0-9a-f]{24}
def publish(b:Publish,req:Request):
    accounts.check_origin(req);a=accounts.current(req);accounts.rate('community-publish:'+a['id'],10,600)
    with h.database() as (db,p):
        schema(db)
        row=db.execute(f"SELECT id,creator,spec,revision FROM jack_community_games WHERE id={p} AND owner={p} AND status='draft' AND revision={p}",(b.id[10:],a['id'],b.revision)).fetchone()
        if not row:raise HTTPException(404,'Draft not found or changed')
        simulate(json.loads(row[2]))
        cur=db.execute(f"UPDATE jack_community_games SET status='published',creator={p},updated={p} WHERE id={p} AND owner={p} AND status='draft' AND revision={p}",(a['name'],time.time(),row[0],a['id'],b.revision))
        if cur.rowcount!=1:raise HTTPException(409,'Draft changed')
    return {'game':public((row[0],a['name'],row[2],row[3]))}
@router.post('/discard')
def discard(b:Publish,req:Request):
    accounts.check_origin(req);a=accounts.current(req)
    with h.database() as (db,p):
        schema(db)
        cur=db.execute(f"DELETE FROM jack_community_games WHERE id={p} AND owner={p} AND status='draft' AND revision={p}",(b.id[10:],a['id'],b.revision))
        if cur.rowcount!=1:raise HTTPException(404,'Draft not found')
    return {'ok':True}
)
    revision:int=Field(default=0,ge=0)

@router.post('/manual')
def manual_design(b:ManualDesign,req:Request):
    accounts.check_origin(req);a=accounts.current(req)
    accounts.rate('community-manual:'+a['id'],10,600)
    accounts.rate('community-manual-global',60,600)
    previous(a,b)  # ownership and revision checks are identical to the AI builder
    try:result=simulate(b.spec.model_dump())
    except ValueError:raise HTTPException(422,'Design did not pass simulation') from None
    game=save(a,b,b.spec)
    return {'game':draft_preview(game),'reply':'Your manual game passed the same rule validation and bot simulations as AI designs. Review the exact rules before publishing.','simulation':result,'source':'Manual designer'}

@router.post('/publish')
def publish(b:Publish,req:Request):
    accounts.check_origin(req);a=accounts.current(req);accounts.rate('community-publish:'+a['id'],10,600)
    with h.database() as (db,p):
        schema(db)
        row=db.execute(f"SELECT id,creator,spec,revision FROM jack_community_games WHERE id={p} AND owner={p} AND status='draft' AND revision={p}",(b.id[10:],a['id'],b.revision)).fetchone()
        if not row:raise HTTPException(404,'Draft not found or changed')
        simulate(json.loads(row[2]))
        cur=db.execute(f"UPDATE jack_community_games SET status='published',creator={p},updated={p} WHERE id={p} AND owner={p} AND status='draft' AND revision={p}",(a['name'],time.time(),row[0],a['id'],b.revision))
        if cur.rowcount!=1:raise HTTPException(409,'Draft changed')
    return {'game':public((row[0],a['name'],row[2],row[3]))}
@router.post('/discard')
def discard(b:Publish,req:Request):
    accounts.check_origin(req);a=accounts.current(req)
    with h.database() as (db,p):
        schema(db)
        cur=db.execute(f"DELETE FROM jack_community_games WHERE id={p} AND owner={p} AND status='draft' AND revision={p}",(b.id[10:],a['id'],b.revision))
        if cur.rowcount!=1:raise HTTPException(404,'Draft not found')
    return {'ok':True}
