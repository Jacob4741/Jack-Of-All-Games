"""Shared card primitives and authoritative action validation for casual expansions."""
import random
from collections import Counter
from itertools import combinations
RANKS='23456789TJQKA'; SUITS='SHDC'
def deck(): return [r+s for r in RANKS for s in SUITS]
def rank(c): return RANKS.index(c[0])+2
def low(c): return 1 if c[0]=='A' else rank(c)
def red(c): return c[1] in 'HD'
def cardtext(c):
    if c[0]=='X':return 'Joker'
    return ('10' if c[0]=='T' else c[0])+dict(S='♠',H='♥',D='♦',C='♣').get(c[1],c[1])
def action(action_type,label,**data): return dict(type=action_type,label=label,**data)
class Game:
    def __init__(self,n,seed=None):
        self.n=n; self.rng=random.Random(seed); self.hands=[[] for _ in range(n)]; self.turn=0; self.round=0;self.dealer=n-1
        self.points=[0]*n;self.finished=False;self.winners=[];self.events=[];self.event_total=0;self.phase='';self.stock=[];self.discard=[];self.table=[];self.start()
    def shuffled(self,cards=None):
        d=list(deck() if cards is None else cards);self.rng.shuffle(d);return d
    def deal(self,k,cards=None):
        self.stock=self.shuffled(cards);self.hands=[[self.stock.pop() for _ in range(k)] for _ in range(self.n)]
    def note(self,s):self.event_total+=1;self.events.append(str(s));self.events=self.events[-120:]
    def next(self,i=None):return ((self.turn if i is None else i)+1)%self.n
    def advance(self):self.turn=self.next()
    def end(self,winners):self.finished=True;self.winners=list(winners);self.phase='finished';self.note('Match complete.')
    def best(self,values,minimum=False):
        target=(min if minimum else max)(values);return [i for i,v in enumerate(values) if v==target]
    def start_round(self):self.round+=1;self.dealer=self.next(self.dealer);self.turn=self.next(self.dealer)
    def legal(self,i):return [] if self.finished or i!=self.turn else self.actions(i)
    def act(self,i,a):
        # Clients submit exactly an advertised action; no client-supplied scores, cards or outcomes.
        if a not in self.legal(i):raise ValueError('That move is no longer legal.')
        before=self.event_total
        self.apply(i,a)
        if self.event_total==before:
            # Generic public action only; never publish selected private cards or guesses.
            self.note(f'Seat {i+1}: '+a['type'].replace('_',' ')+'.')
        if hasattr(self,'replay_frames'):
            from ..archive import capture
            capture(self,self.replay_kind,i,a['type'])
    def bot(self,i):
        moves=self.legal(i)
        if not moves:return None
        return self.rng.choice(moves)
    def public(self):return {}
    def view(self,i):
        return dict(turn=self.turn,round=self.round,phase=self.phase,finished=self.finished,winners=self.winners,hand=list(self.hands[i]),counts=list(map(len,self.hands)),points=self.points[:],stock=len(self.stock),discard=self.discard[-1] if self.discard else None,table=self.table,events=self.events[:],event_total=self.event_total,actions=self.legal(i),extra=self.public())
    def discard_card(self,i,c):self.hands[i].remove(c);self.discard.append(c)
    def replenish(self):
        if not self.stock and len(self.discard)>1:
            self.stock=self.shuffled(self.discard[:-1]);self.discard=self.discard[-1:]
    def bot_pref(self,i,order):
        acts=self.legal(i);return min(acts,key=lambda a:order.get(a['type'],99)) if acts else None
