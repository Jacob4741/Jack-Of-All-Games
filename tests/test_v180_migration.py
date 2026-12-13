"""Migration contract tests; never call paid providers or a production database."""
import json, random
import pytest
from fastapi.testclient import TestClient
from backend import settings, serverless_state as state, main, free_coach
from backend.expansion import REGISTRY,create
from backend.expansion import api as expansion
from backend.community_engine import CommunityGame

def test_default_gates(monkeypatch):
    for name,key in [('gemini','GEMINI_API_KEY'),('elevenlabs','ELEVENLABS_API_KEY'),('mastra','MASTRA_URL'),('solana','SOLANA_ISSUER_KEYPAIR')]:
        monkeypatch.setenv(key,'never-send-this')
        monkeypatch.delenv('ENABLE_'+name.upper(),raising=False)
        assert not settings.enabled(name)
        assert settings.credential(name,key)==''
    assert free_coach.reply('why do I keep losing','spades',{'status':'unavailable'})['source']=='Rule-based coach'

@pytest.mark.parametrize('kind',sorted(REGISTRY))
def test_all_expansion_game_snapshots(kind):
    n=REGISTRY[kind][1][0]
    game=create(kind,n,123)
    room=expansion.Room('ABCDEF',kind,n,'owner',players=[expansion.Seat('owner','Owner')]+[expansion.Seat(None,'Bot',True) for _ in range(n-1)],game=game)
    clone=state.decode(state.encode(room))
    assert type(clone.game)==type(game)
    assert clone.game.rng.getstate()==game.rng.getstate()
    for i in range(n):assert clone.game.view(i)==game.view(i)
    # Repeat after actual legal moves: captures evolving data types and hidden state.
    for _ in range(12):
        if game.finished:break
        legal=[i for i in range(n) if game.legal(i)]
        if not legal:break
        i=legal[0];a=game.legal(i)[0]
        game.act(i,a)
        clone=state.decode(state.encode(room))
        for j in range(n):assert clone.game.view(j)==game.view(j)

def test_community_spec_roundtrip():
    spec=dict(name='Test game',description='Follow suit to win',players=4,archetype='trick_taking',hand_size=5)
    g=CommunityGame(spec,123)
    r=expansion.Room('ABCDEF','community-test',4,'owner',game=g)
    copy=state.decode(state.encode(r))
    assert copy.game.spec.model_dump()==g.spec.model_dump()
    assert copy.game.view(0)==g.view(0)

@pytest.mark.parametrize('kind',list(main.GAMES))
def test_classic_snapshot(kind):
    r=main.Room('ABCDEF',kind,'medium');r.players[0]=main.Player('Human',ws=True)
    r.game=main.Game(kind,random.Random(123),standard=True)
    r.reports[0]={'text':'Report'};r.audio[('report',0,0)]=b'audio'
    copy=state.decode(state.encode(r))
    assert copy.players[0].token==r.players[0].token
    assert copy.players[0].ws is True
    assert copy.audio==r.audio
    assert copy.game.rng.getstate()==r.game.rng.getstate()
    assert copy.game.view(0)==r.game.view(0)
    assert copy.lock is not r.lock and copy.bot_task is None

def test_scope_classifier():
    assert state.route_scope('/api/expansion/state/ABCDEF','GET',{})==(True,['expansion:ABCDEF'])
    assert state.route_scope('/api/room/action','POST',{'code':'abcdef'})==(True,['classic:ABCDEF'])
    assert state.route_scope('/api/jack/spectate/ABCDEF','GET',{})==(True,['classic:ABCDEF','expansion:ABCDEF'])
    assert state.route_scope('/api/ask-jack','POST',{})==(False,None)
    assert state.route_scope('/api/ranked/match','POST',{})==(True,None)

def test_http_classic_across_requests(monkeypatch):
    # In-memory test double for the Redis transaction boundary, not a production fallback.
    stored={}
    monkeypatch.setenv('JACK_SERVERLESS','1')
    monkeypatch.setenv('JACK_REQUIRE_ACCOUNT','0')
    monkeypatch.setattr(state,'acquire',lambda fields:('lease',{k:v for k,v in stored.items() if fields is None or k in fields}))
    def commit(token,old,scope):
        for k in old:stored.pop(k,None)
        for family,rooms in scope.items():
            for code,r in rooms.items():stored[family+':'+code]=state.encode(r)
    monkeypatch.setattr(state,'commit',commit)
    monkeypatch.setattr(state,'release',lambda _:None)
    monkeypatch.setattr(main._jack_matches,'checkpoint',lambda *a,**kw:True)
    monkeypatch.setattr(main._jack_accounts,'current',lambda *a,**kw:None)
    monkeypatch.setattr(main._jack_accounts,'rate',lambda *a,**kw:None)
    with TestClient(main.app) as client:
        first=client.post('/api/create',json={'game':'spades','name':'One','match_format':'quick'})
        assert first.status_code==200,first.text
        auth={k:first.json()[k] for k in ('code','token')}
        response=client.post('/api/room/state',json=auth)
        assert response.status_code==200,response.text
        waiting=response.json();assert waiting['game'] is None
        response=client.post('/api/room/action',json={**auth,'revision':waiting['revision'],'message':{'type':'start'}})
        assert response.status_code==200,response.text
        started=response.json();assert started['game']['phase']=='bid'
        assert len(started['game']['hand'])==13
        assert len(stored)==1
        response=client.post('/api/room/action',json={**auth,'revision':started['revision'],'message':{'type':'move','action':{'type':'bid','value':2}}})
        assert response.status_code==200,response.text
        result=response.json();assert result['game']['bids'][0]==2
        stale=client.post('/api/room/action',json={**auth,'revision':started['revision'],'message':{'type':'move','action':{'type':'bid','value':8}}})
        assert stale.json()['action_error']
        bad=client.post('/api/room/state',json={**auth,'token':'bad'})
        assert bad.status_code==403


def test_redis_fenced_transactions(monkeypatch):
    import os,uuid
    url=os.getenv('JACK_TEST_REDIS_URL')
    if not url:pytest.skip('Disposable Redis test service not configured')
    import redis
    r=redis.Redis.from_url(url,decode_responses=True)
    monkeypatch.setenv('JACK_STATE_NAMESPACE','ci-'+uuid.uuid4().hex)
    monkeypatch.setattr(state,'command',r.execute_command)
    lock,store=state.lock_keys()
    try:
        token,old=state.acquire(None)
        assert old=={}
        room=main.Room('ABCDEF','spades','medium')
        state.commit(token,old,{'classic':{'ABCDEF':room},'expansion':{}})
        token,old=state.acquire(['classic:ABCDEF'])
        assert state.decode(old['classic:ABCDEF']).code=='ABCDEF'
        # A replacement lease must reject writes from the old owner.
        r.delete(lock)
        new_token,new_old=state.acquire(None)
        with pytest.raises(state.StateUnavailable):
            state.commit(token,old,{'classic':{},'expansion':{}})
        state.release(token)
        assert r.get(lock)==new_token
        state.commit(new_token,new_old,{'classic':{},'expansion':{}})
        assert r.hlen(store)==0
        assert state.rate_limit('test',1,60)
        assert not state.rate_limit('test',1,60)
    finally:
        for key in r.scan_iter(state.namespace()+':*'):r.delete(key)


def test_postgres_migration_preserves_rows(monkeypatch):
    import os,uuid
    url=os.getenv('JACK_TEST_POSTGRES_URL')
    if not url:pytest.skip('Disposable PostgreSQL test service not configured')
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo
    from scripts.migrate_postgres import migrate
    source_name='jack_src_'+uuid.uuid4().hex[:12]
    target_name='jack_dst_'+uuid.uuid4().hex[:12]
    with psycopg.connect(url,autocommit=True) as admin:
        for name in (source_name,target_name):
            admin.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
        try:
            source_url=make_conninfo(url,dbname=source_name)
            target_url=make_conninfo(url,dbname=target_name)
            with psycopg.connect(source_url) as src:
                src.execute('CREATE TABLE jack_accounts (id TEXT PRIMARY KEY, password_hash TEXT NOT NULL, rating INTEGER DEFAULT 1000)')
                src.execute('CREATE TABLE jack_history (id TEXT PRIMARY KEY, account_id TEXT REFERENCES jack_accounts(id), result JSONB)')
                src.execute('CREATE INDEX idx_history_account ON jack_history(account_id)')
                src.execute("INSERT INTO jack_accounts VALUES ('account1','fake-test-hash',1234)")
                src.execute("INSERT INTO jack_history VALUES ('game1','account1','{\"won\":true}')")
            with psycopg.connect(source_url) as src,psycopg.connect(target_url) as dst:
                migrate(src,dst,False)
                assert dst.execute("SELECT to_regclass('public.jack_accounts')").fetchone()[0] is None
                dst.rollback()
            with psycopg.connect(source_url) as src,psycopg.connect(target_url) as dst:
                migrate(src,dst,True)
            with psycopg.connect(target_url) as dst:
                assert dst.execute('SELECT * FROM jack_accounts').fetchone()==('account1','fake-test-hash',1234)
                assert dst.execute('SELECT result FROM jack_history').fetchone()[0]=={'won':True}
                assert dst.execute("SELECT to_regclass('public.idx_history_account')").fetchone()[0]
            with psycopg.connect(source_url) as src,psycopg.connect(target_url) as dst:
                with pytest.raises(RuntimeError,match='not empty'):migrate(src,dst,True)
        finally:
            for name in (source_name,target_name):
                admin.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(name)))


def test_vercel_marketplace_redis_aliases(monkeypatch):
    for key in ('UPSTASH_REDIS_REST_URL','UPSTASH_REDIS_REST_TOKEN','KV_REST_API_URL','KV_REST_API_TOKEN'):
        monkeypatch.delenv(key,raising=False)
    monkeypatch.setenv('KV_REST_API_URL','https://example.invalid/')
    monkeypatch.setenv('KV_REST_API_TOKEN','fake-test-token')
    assert settings.redis_ready()
    assert settings.redis_credentials()==('https://example.invalid','fake-test-token')
    monkeypatch.setenv('UPSTASH_REDIS_REST_URL','https://other.invalid')
    assert settings.redis_credentials()==('https://example.invalid','fake-test-token')
    monkeypatch.setenv('UPSTASH_REDIS_REST_TOKEN','another-fake-token')
    assert settings.redis_credentials()==('https://other.invalid','another-fake-token')
