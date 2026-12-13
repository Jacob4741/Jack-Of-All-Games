from . import settings
"""Optional Devnet achievement receipts. Mount before the catch-all static route."""
import asyncio
import base64
import json
import os
import uuid
import time
import logging
from . import accounts, coach_history

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

RPC = 'https://api.devnet.solana.com'
MEMO = 'MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr'
MAX_CLAIMS = 30  # per server process; dedicated devnet-only wallet

log = logging.getLogger(__name__)

class IssuerUnavailable(RuntimeError):
    pass

class ExpansionClaim(BaseModel):
    match_id: str

class Claim(BaseModel):
    code: str
    token: str


def eligible(g, seat):
    if not g.finished or getattr(g,'rank_void',False):
        return []
    badges = ['Round Complete']
    if seat in g.winners and len(g.winners) < 4:
        badges.append('Royal Victory')
    if g.kind == 'euchre' and (any(h['tricks'][seat]+h['tricks'][(seat+2)%4]==5 for h in g.hand_summaries) if getattr(g,'hand_summaries',[]) else g.tricks[seat]+g.tricks[(seat+2)%4]==5):
        badges.append('Perfect Partnership')
    if g.kind == 'hearts' and g.points[seat] == 0:
        badges.append('Heart of Steel')
    if g.kind == 'cheat' and g.metrics[seat].get('successful_challenges', 0) > 0:
        badges.append('Bluff Buster')
    return badges


async def rpc(client, method, params):
    response = await client.post(RPC, json={'jsonrpc':'2.0','id':1,'method':method,'params':params})
    response.raise_for_status()
    result = response.json()
    if 'error' in result:
        raise RuntimeError('Solana RPC rejected request (code '+str(result['error'].get('code') if isinstance(result['error'],dict) else 'unknown')+')')
    return result['result']


def issuer_keypair():
    from solders.keypair import Keypair
    raw=settings.credential('solana','SOLANA_ISSUER_KEYPAIR')
    if not raw:
        raise IssuerUnavailable('Solana issuer is not configured.')
    try:
        return Keypair.from_json(raw) if raw.startswith('[') else Keypair.from_base58_string(raw)
    except Exception:
        raise IssuerUnavailable('Invalid Devnet issuer keypair. Use a Solana CLI JSON array or base58 keypair.') from None

async def issuer_balance(client,issuer):
    return int((await rpc(client,'getBalance',[str(issuer.pubkey()),{'commitment':'confirmed'}]))['value'])

async def prepare(client, game, badges):
    # Lazy imports keep the existing game playable without Solana installed.
    from solders.keypair import Keypair
    from solders.hash import Hash
    from solders.instruction import Instruction, AccountMeta
    from solders.pubkey import Pubkey
    from solders.transaction import Transaction
    issuer = issuer_keypair()
    if await issuer_balance(client,issuer)<5000:
        raise IssuerUnavailable('Insufficient Devnet SOL in issuer wallet. Fund the public issuer address.')
    award = uuid.uuid4().hex
    memo = json.dumps({'app':'jackofallgames.club','v':1,'award':award,'game':game,'badges':badges}, separators=(',', ':'))
    latest = (await rpc(client, 'getLatestBlockhash', [{'commitment':'confirmed'}]))['value']
    instruction = Instruction(Pubkey.from_string(MEMO), memo.encode(), [AccountMeta(issuer.pubkey(), True, False)])
    tx = Transaction.new_signed_with_payer([instruction], issuer.pubkey(), [issuer], Hash.from_string(latest['blockhash']))
    signature = str(tx.signatures[0])
    receipt = {'award':award,'badges':badges,'game':game,'issuer':str(issuer.pubkey()),'signature':signature,
               'explorer':'https://explorer.solana.com/tx/'+signature+'?cluster=devnet','status':'pending'}
    return receipt, base64.b64encode(bytes(tx)).decode(), latest['lastValidBlockHeight']


async def check(client, receipt, last_valid_height):
    status = (await rpc(client, 'getSignatureStatuses', [[receipt['signature']], {'searchTransactionHistory': True}]))['value'][0]
    if status is not None and status.get('err') is not None:
        receipt['status'] = 'failed'
    elif status is not None and status.get('confirmationStatus') in ('confirmed','finalized'):
        receipt['status'] = status['confirmationStatus']
    elif status is None:
        height = await rpc(client, 'getBlockHeight', [{'commitment':'finalized'}])
        if height > last_valid_height:
            receipt['status'] = 'expired_or_unverified'
    return receipt


def receipt_schema(db):
    db.execute('''CREATE TABLE IF NOT EXISTS jack_solana_receipts (
        account_id TEXT NOT NULL, match_id TEXT NOT NULL, receipt TEXT NOT NULL,
        last_valid_height BIGINT NOT NULL, created_at DOUBLE PRECISION NOT NULL,
        PRIMARY KEY(account_id,match_id))''')
def stored(owner,key):
    with coach_history.database() as (db,p):
        receipt_schema(db)
        row=db.execute(f'SELECT receipt,last_valid_height FROM jack_solana_receipts WHERE account_id={p} AND match_id={p}',(owner,key)).fetchone()
        return (json.loads(row[0]),row[1]) if row else None
def reserve(owner,key,receipt,height):
    with coach_history.database() as (db,p):
        receipt_schema(db)
        # Durable daily cap for the dedicated Devnet issuer; single game server worker.
        n=db.execute(f'SELECT COUNT(*) FROM jack_solana_receipts WHERE created_at>={p}',(time.time()//86400*86400,)).fetchone()[0]
        if n>=MAX_CLAIMS:raise HTTPException(429,'Devnet daily claim limit reached')
        cur=db.execute('INSERT INTO jack_solana_receipts VALUES ('+','.join([p]*5)+') ON CONFLICT DO NOTHING',(owner,key,json.dumps(receipt),height,time.time()))
        return cur.rowcount==1
def update_receipt(owner,key,receipt):
    with coach_history.database() as (db,p):
        receipt_schema(db)
        db.execute(f'UPDATE jack_solana_receipts SET receipt={p} WHERE account_id={p} AND match_id={p}',(json.dumps(receipt),owner,key))

def public_receipt(receipt):
    return {k:v for k,v in receipt.items() if not k.startswith('_')}

def expansion_badges(game,outcome):
    return ['Round Complete']+(['Royal Victory'] if outcome=='win' else []) if outcome in ('win','loss','draw') else []

def expansion_record(owner,match_id):
    from .expansion.api import db_schema
    with coach_history.database() as (db,p):
        db_schema(db)
        row=db.execute(f'SELECT game,outcome FROM jack_expansion_history WHERE account_id={p} AND match_id={p}',(owner,match_id)).fetchone()
    if not row or not expansion_badges(*row):
        raise HTTPException(404,'Completed game not found for this account')
    return row

async def advance_receipt(client,receipt,height,first=False):
    if receipt.get('status')!='pending':return receipt
    # Never create a second signature for an uncertain submission.
    if not first:
        try:await check(client,receipt,height)
        except Exception:
            receipt['message']='Devnet status temporarily unavailable. Check again.'
            return receipt
    if receipt['status']=='pending':
        if receipt.get('_wire'):
            try:
                signature=await rpc(client,'sendTransaction',[receipt['_wire'],{'encoding':'base64','preflightCommitment':'confirmed','maxRetries':2}])
                if signature!=receipt['signature']:raise RuntimeError('Unexpected signature')
                receipt['message']='Submitted to Devnet; waiting for confirmation.'
            except Exception as exc:
                log.warning('SOLANA submission not acknowledged: %s',type(exc).__name__)
                receipt['message']='Submission not acknowledged. Check issuer balance or retry the same signed transaction.'
        else:
            receipt['message']='Older pending receipt; no signed transaction available to resend.'
        try:await check(client,receipt,height)
        except Exception as exc:log.warning('SOLANA status unavailable: %s',type(exc).__name__)
    if receipt['status']!='pending':
        receipt.pop('_wire',None);receipt.pop('message',None)
    return receipt

def build_achievement_router(get_room, seat_for):
    router = APIRouter(prefix='/api/achievements')
    # Demo: memory only, shared by a single Uvicorn process. Not a production ledger.
    claims = {}
    budget_lock = asyncio.Lock()
    issued = 0

    def context(req,request):
        room = get_room(req.code)
        seat = seat_for(room, req.token)
        if getattr(room,'tutorial',False) or not room.game or not room.game.finished:
            raise HTTPException(409, 'Finish your round first')
        # The original app uses one game per room. Include start time to distinguish new games.
        player=room.players[seat] if hasattr(room,'players') else None
        owner=getattr(player,'account_id',None)
        if owner:
            a=accounts.current(request)
            if a['id']!=owner:raise HTTPException(403,'Not your receipt')
        elif accounts.require_account():raise HTTPException(401,'Sign in to claim')
        if not eligible(room.game,seat):raise HTTPException(409,'No eligible achievement')
        return room, seat, (room.code, room.game.events[0]['timestamp'], seat),owner

    @router.get('/health')
    async def health(request:Request):
        accounts.rate('solana-health:'+str(request.client.host),12,60)
        result={'configured':bool(settings.credential('solana','SOLANA_ISSUER_KEYPAIR')),'network':'devnet','ready':False}
        try:
            issuer=issuer_keypair()
            result['issuer']=str(issuer.pubkey())
            async with httpx.AsyncClient(timeout=8) as client:
                result['balance_lamports']=await issuer_balance(client,issuer)
            result['ready']=result['balance_lamports']>=5000
            result['message']='Issuer funded; claim a completed game to verify a transaction.' if result['ready'] else 'Fund this issuer with Devnet SOL.'
        except IssuerUnavailable as exc:result['message']=str(exc)
        except Exception as exc:
            log.warning('SOLANA health failed: %s',type(exc).__name__)
            result['message']='Could not contact Solana Devnet. Try again.'
        return result

    @router.get('/eligible')
    def available(request:Request):
        from .expansion.api import db_schema
        a=accounts.current(request)
        with coach_history.database() as (db,p):
            db_schema(db);receipt_schema(db)
            rows=db.execute(f"SELECT match_id,game,outcome FROM jack_expansion_history WHERE account_id={p} AND outcome IN ('win','loss','draw') ORDER BY finished_at DESC LIMIT 100",(a['id'],)).fetchall()
            existing={r[0] for r in db.execute(f'SELECT match_id FROM jack_solana_receipts WHERE account_id={p}',(a['id'],)).fetchall()}
        return {'matches':[{'match_id':m,'game':g,'badges':expansion_badges(g,o)} for m,g,o in rows if 'expansion:'+m not in existing]}

    @router.get('/receipts')
    def receipts(request:Request):
        a=accounts.current(request)
        with coach_history.database() as (db,p):
            receipt_schema(db)
            rows=db.execute(f'SELECT match_id,receipt FROM jack_solana_receipts WHERE account_id={p} ORDER BY created_at DESC LIMIT 100',(a['id'],)).fetchall()
        return {'receipts':[dict(public_receipt(json.loads(r)),match_id=k) for k,r in rows]}

    @router.post('/receipts/status')
    async def receipt_status(request:Request,match_id:str):
        accounts.check_origin(request);a=await asyncio.to_thread(accounts.current,request)
        accounts.rate('receipt:'+a['id'],15,60)
        async with budget_lock:
            entry=await asyncio.to_thread(stored,a['id'],match_id)
            if not entry:raise HTTPException(404,'Receipt unavailable')
            receipt,height=entry
            if receipt['status']=='pending' and settings.enabled('solana'):
                async with httpx.AsyncClient(timeout=8) as client:
                    await advance_receipt(client,receipt,height)
                await asyncio.to_thread(update_receipt,a['id'],match_id,receipt)
        return public_receipt(receipt)

    async def issue(owner,key,game,badges):
        nonlocal issued
        if not settings.enabled('solana'):raise HTTPException(503,'Blockchain issuance is disabled; existing receipts are preserved.')
        async with budget_lock:
            entry=await asyncio.to_thread(stored,owner,str(key)) if owner else claims.get(key)
            async with httpx.AsyncClient(timeout=8) as client:
                first=False
                if entry is None:
                    if not settings.credential('solana','SOLANA_ISSUER_KEYPAIR'):
                        raise HTTPException(503,'Solana issuer is not configured. Ask the host to configure Devnet.')
                    if not owner and issued>=MAX_CLAIMS:
                        raise HTTPException(429,'Devnet demo claim limit reached')
                    try:receipt,wire,height=await prepare(client,game,badges)
                    except IssuerUnavailable as exc:raise HTTPException(503,str(exc)) from None
                    except Exception as exc:
                        log.warning('SOLANA prepare failed: %s',type(exc).__name__)
                        raise HTTPException(502,'Could not prepare Devnet transaction. Check issuer funding and RPC health.') from None
                    receipt['_wire']=wire
                    if owner:
                        reserved=await asyncio.to_thread(reserve,owner,str(key),receipt,height)
                        if not reserved:
                            entry=await asyncio.to_thread(stored,owner,str(key))
                            if not entry:raise HTTPException(503,'Receipt reservation unavailable')
                        else:entry=(receipt,height);first=True
                    else:
                        issued+=1
                        entry=(receipt,height);claims[key]=entry;first=True
                receipt,height=entry
                await advance_receipt(client,receipt,height,first=first)
                if owner:await asyncio.to_thread(update_receipt,owner,str(key),receipt)
                return public_receipt(receipt)

    @router.post('/expansion/preview')
    async def expansion_preview(req:ExpansionClaim,request:Request):
        accounts.check_origin(request)
        a=await asyncio.to_thread(accounts.current,request)
        game,outcome=await asyncio.to_thread(expansion_record,a['id'],req.match_id)
        entry=await asyncio.to_thread(stored,a['id'],'expansion:'+req.match_id)
        return {'badges':expansion_badges(game,outcome),'enabled':bool(settings.credential('solana','SOLANA_ISSUER_KEYPAIR')),'receipt':public_receipt(entry[0]) if entry else None}

    @router.post('/expansion/claim')
    async def expansion_claim(req:ExpansionClaim,request:Request):
        accounts.check_origin(request)
        a=await asyncio.to_thread(accounts.current,request)
        accounts.rate('solana-claim:'+a['id'],15,60)
        game,outcome=await asyncio.to_thread(expansion_record,a['id'],req.match_id)
        return await issue(a['id'],'expansion:'+req.match_id,game,expansion_badges(game,outcome))

    @router.post('/preview')
    async def preview(req: Claim, request:Request):
        room, seat, key, owner = await asyncio.to_thread(context,req,request)
        entry=await asyncio.to_thread(stored,owner,str(key)) if owner else claims.get(key)
        return {'badges':eligible(room.game, seat), 'enabled':bool(settings.credential('solana','SOLANA_ISSUER_KEYPAIR')),
                'receipt':public_receipt(entry[0]) if entry else None}

    @router.post('/claim')
    async def claim(req:Claim,request:Request):
        accounts.check_origin(request)
        room,seat,key,owner=await asyncio.to_thread(context,req,request)
        accounts.rate('solana-claim:'+(owner or str(request.client.host)),15,60)
        # Never block gameplay while waiting on a blockchain RPC call.
        async with room.lock:
            game=room.game.kind
            badges=eligible(room.game,seat)
            if not badges:raise HTTPException(409,'No eligible achievement')
        return await issue(owner,key,game,badges)
    return router
