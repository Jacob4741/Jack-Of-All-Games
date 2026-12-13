"""Private, server-verified round history for Jack's educational coach."""
import hashlib
import json
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from . import match_records as records, settings

ROOT = Path(__file__).resolve().parent.parent
METRICS = ('plays', 'partner_already_winning', 'overtakes_partner', 'challenges',
           'successful_challenges', 'truthful_plays', 'bluffs')
DDL = '''CREATE TABLE IF NOT EXISTS jack_coach_rounds (
 profile_hash TEXT NOT NULL, round_id TEXT NOT NULL, game TEXT NOT NULL,
 finished_at DOUBLE PRECISION NOT NULL, won INTEGER NOT NULL, payload TEXT NOT NULL,
 PRIMARY KEY(profile_hash, round_id))'''

@contextmanager
def database():
    url = os.getenv('DATABASE_URL', '')
    if url:
        import psycopg
        with psycopg.connect(url, connect_timeout=4) as db:
            # Neon pooled connections can reject libpq startup options.
            # Apply the timeout inside the transaction instead.
            db.execute("SET LOCAL statement_timeout = '5000ms'")
            yield db, '%s'
    else:
        if settings.serverless():raise RuntimeError('DATABASE_URL is required on Vercel; ephemeral SQLite is disabled')
        with sqlite3.connect(ROOT/'games.sqlite3', timeout=5) as db:
            yield db, '?'

def prepare(db):
    db.execute(DDL)
    records.prepare(db)
    db.execute('CREATE INDEX IF NOT EXISTS jack_coach_lookup ON jack_coach_rounds(profile_hash, game, finished_at DESC)')

def join(join_room, room, name, identity):
    result = join_room(room, name)
    if isinstance(identity, str) and re.fullmatch(r'[0-9a-f]{64}', identity):
        room.players[result['seat']].coach_profile_hash = hashlib.sha256(identity.encode()).hexdigest()
    return result

def round_id(room):
    return records.match_id(room)

def save_round(room):
    if getattr(room,'tutorial',False) or not room.game or not room.game.finished or getattr(room.game,'rank_void',False) or getattr(room, '_coach_saved', False):
        return
    g=room.game
    people=list(records.participants(room))
    if not people: return
    try:
        with database() as (db, ph):
            prepare(db)
            for i,identity in people:
                outcome='draw' if getattr(g,'draw',False) else 'win' if i in g.winners else 'loss'
                payload=dict(records.summary(g,i),outcome=outcome,won=outcome=='win')
                row=(identity,round_id(room)+f':{i}',g.kind,g.events[-1]['timestamp'],int(outcome=='win') if outcome!='draw' else -1,json.dumps(payload))
                db.execute('INSERT INTO jack_coach_rounds VALUES ('+','.join([ph]*6)+') ON CONFLICT DO NOTHING',row)
                records.write(db, ph, room, i, identity, outcome, payload)
                from .learning import update_completed
                update_completed(db,ph,identity,g.kind)
        room._coach_saved=True
    except Exception as exc:
        print('Jack coach history write failed:',type(exc).__name__,flush=True)

def normalize(payload):
    data=json.loads(payload) if isinstance(payload,str) else dict(payload)
    if 'schema_version' not in data:
        data.update(schema_version=1,format='legacy',hands_completed=None,total_tricks=None,total_bid=None)
    data.setdefault('outcome','win' if data.get('won') else 'loss')
    return data

def context_for(room, seat):
    identity = getattr(room.players[seat], 'coach_profile_hash', None)
    result = {'status': 'no_identity', 'same_game_rounds': 0, 'same_game_wins': 0, 'recent_rounds': []}
    if not identity:
        return result
    save_round(room)
    g = room.game
    # Exclude every seat in the current round; never include the current round in the comparison.
    try:
        with database() as (db, ph):
            prepare(db)
            args = (identity, g.kind, round_id(room)+':%')
            where = f'profile_hash={ph} AND game={ph} AND round_id NOT LIKE {ph}'
            count, wins = db.execute('SELECT COUNT(*), COALESCE(SUM(CASE WHEN won=1 THEN 1 ELSE 0 END),0) FROM jack_coach_rounds WHERE '+where, args).fetchone()
            records = db.execute('SELECT finished_at,payload FROM jack_coach_rounds WHERE '+where+' ORDER BY finished_at DESC LIMIT 10', args).fetchall()
        result.update(status='available', same_game_rounds=int(count), same_game_wins=int(wins), recent_rounds=[dict(normalize(payload),date=datetime.fromtimestamp(ts,timezone.utc).date().isoformat()) for ts,payload in records])
        print(f'Jack coach history: {count} prior {g.kind} rounds ({"Tiger Data" if os.getenv("DATABASE_URL") else "SQLite"})',flush=True)
    except Exception as exc:
        result['status']='unavailable'
        print('Jack coach history read failed:',type(exc).__name__,flush=True)
    return result

def instruction(context):
    return ('\n\nSERVER-VERIFIED PLAYER HISTORY (previous rounds of this same game only, newest first): '
            +json.dumps(context, separators=(',',':'))+
            '\nUse this historical evidence to compare with current-round metrics when appropriate. '
            'State the sample size; never invent a trend or claim a prior round if history is empty or unavailable. Compare only the same match format and use per-hand rates. Legacy records may contain final-hand-only statistics and must not be treated as match totals. '
            'An overtake is not necessarily a mistake; evaluate opportunities and context. '
            'Do not infer personality or equate game bluffing with dishonesty in life. '
            'Give one specific next-round experiment. Do not repeat the raw JSON.\n')

def baseline(text, context):
    # Keep deterministic fallback readable and make baseline-consuming Mastra helpers history-aware.
    n = context['same_game_rounds']
    if context['status'] != 'available':
        return text+'\n\nPrior-round history is unavailable for this session.'
    if not n:
        return text+'\n\nThis is your first recorded round of this game for this player profile.'
    recent = context['recent_rounds']
    parts = [f'Previous rounds of this game: {n}; wins: {context["same_game_wins"]}.']
    if recent:
        m=recent[0]
        trick_label='total tricks' if m.get('schema_version')==2 else 'recorded tricks (legacy; scope unknown)'
        parts.append(f'Last match ({m.get("format","legacy")}): {m["points"]} points, {m["tricks"]} {trick_label}; metrics: '+', '.join(f'{k.replace("_"," ")} {v}' for k,v in m['metrics'].items())+'.')
    return text+'\n\n'+' '.join(parts)

def augment(payload, context):
    """Use existing textual fields, not extra unrecognized Mastra schema keys."""
    addition = instruction(context)
    if not isinstance(payload, dict):
        return payload
    # Gemini generateContent shape.
    if isinstance(payload.get('contents'), list):
        for content in payload['contents']:
            if isinstance(content,dict) and content.get('role','user')=='user':
                for part in content.get('parts',[]):
                    if isinstance(part,dict) and isinstance(part.get('text'),str):
                        part['text'] += addition
                        return payload
    # Common Mastra agent/workflow envelopes. Add to a field that already exists.
    def walk(obj):
        if not isinstance(obj,dict): return False
        for k in ('baseline','prompt','message','text','input'):
            if isinstance(obj.get(k),str):
                obj[k]+=addition; return True
        messages=obj.get('messages')
        if isinstance(messages,str):
            obj['messages']+=addition; return True
        if isinstance(messages,list):
            for msg in reversed(messages):
                if isinstance(msg,dict) and msg.get('role')=='user' and isinstance(msg.get('content'),str):
                    msg['content']+=addition; return True
        for k in ('inputData','input','data','context','payload'):
            if walk(obj.get(k)): return True
        return False
    if not walk(payload):
        print('Jack coach history: unrecognized coach payload; wire history into Mastra explicitly.',flush=True)
    return payload

def annotate(result, context):
    if isinstance(result,dict):
        result['history_rounds']=context['same_game_rounds']
        result['history_status']=context['status']
    return result
