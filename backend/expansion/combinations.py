"""Five-card combinations and Scopa captures."""
from .core import *
from .casino import poker5

def big_rank(c):return ((rank(c)-3)%13,'DCHS'.index(c[1]))
def big_value(cs):
    n=len(cs)
    if n in (1,2,3):
        if len({c[0] for c in cs})!=1:return None
        return (0,*max(map(big_rank,cs)))
    if n!=5:return None
    p=poker5(cs);kind=p[0]
    # Straight ranking uses 3..2, no wrap. Flush/full house/quads/straight flush.
    v=sorted(big_rank(c)[0] for c in cs);straight=len(set(v))==5 and v[-1]-v[0]==4
    flush=len({c[1] for c in cs})==1
    if straight and flush:return (5,*max(map(big_rank,cs)))
    if kind==7:return (2,(p[1]-3)%13)
    if kind==6:return (4,(p[1]-3)%13)
    if flush:return (3,'DCHS'.index(cs[0][1]),*sorted(v,reverse=True))
    if straight:return (1,*max(map(big_rank,cs)))
    return None

class BigTwo(Game):
    def start(self):
        self.start_round();self.deal(13);self.turn=next(i for i,h in enumerate(self.hands) if '3D' in h);self.first=True;self.last=None;self.combo=[];self.passes=0;self.phase='play'
    def advance(self):self.turn=(self.turn-1)%4
    def actions(self,i):
        out=[];h=self.hands[i]
        for n in ([len(self.combo)] if self.combo else [1,2,3,5]):
            for cs in combinations(h,n):
                if self.first and '3D' not in cs:continue
                v=big_value(cs)
                if v is not None and (not self.combo or v>big_value(self.combo)):out.append(action('play','Play '+', '.join(map(cardtext,cs)),cards=list(cs)))
        return out+([action('pass','Pass')] if self.combo else [])
    def apply(self,i,a):
        if a['type']=='pass':
            self.passes+=1
            if self.passes==3:self.combo=[];self.table=[];self.turn=self.last;self.passes=0
            else:self.advance()
            return
        cs=a['cards'];self.combo=cs;self.table=cs[:];self.first=False;self.last=i;self.passes=0
        for c in cs:self.hands[i].remove(c)
        if not self.hands[i]:self.points=[-len(h) for h in self.hands];self.end([i])
        else:self.advance()
    def bot(self,i):
        a=self.legal(i);plays=[x for x in a if x['type']=='play']
        return min(plays,key=lambda x:(-len(x['cards']),big_value(x['cards']))) if plays else a[-1]

def scopa_value(c):return {'A':1,'J':8,'Q':9,'K':10}.get(c[0],rank(c))
def captures(table,v):
    single=[(i,) for i,c in enumerate(table) if scopa_value(c)==v]
    if single:return single
    out=[]
    def visit(start,remaining,picked):
        if remaining==0:
            if len(picked)>1:out.append(tuple(picked))
            return
        for j in range(start,len(table)):
            w=scopa_value(table[j])
            if w<=remaining:visit(j+1,remaining-w,picked+[j])
    visit(0,v,[])
    return out
class Scopa(Game):
    def start(self):
        self.start_round();self.team_count=self.n//2 if self.n in (4,6) else self.n
        while True:
            self.deal(3,[c for c in deck() if c[0] not in '89T']);self.table=[self.stock.pop() for _ in range(4)]
            if sum(c[0]=='K' for c in self.table)<3:break
        self.captured=[[] for _ in range(self.team_count)];self.sweeps=[0]*self.team_count;self.last=None;self.phase='play'
    def team(self,i):return i%self.team_count
    def advance(self):self.turn=(self.turn-1)%self.n
    def actions(self,i):
        return [action('play',f'{cardtext(c)}'+(' captures '+', '.join(cardtext(self.table[j]) for j in cs) if cs else ' to table'),card=c,capture=list(cs)) for c in self.hands[i] for cs in captures(self.table,scopa_value(c)) or [()]]
    def apply(self,i,a):
        c=a['card'];self.hands[i].remove(c);t=self.team(i);cs=a['capture']
        if cs:
            self.captured[t]+=[c]+[self.table[j] for j in cs]
            for j in sorted(cs,reverse=True):self.table.pop(j)
            self.last=t
            if not self.table and (self.stock or any(self.hands)):self.sweeps[t]+=1
        else:self.table.append(c)
        self.advance()
        if not any(self.hands):
            if self.stock:
                # 4/6-player deals leave equal final batches; 3-player likewise.
                for _ in range(min(3,len(self.stock)//self.n)):
                    for k in range(self.n):self.hands[(self.turn-k)%self.n].append(self.stock.pop())
            else:self.score()
    def score(self):
        if self.last is not None:self.captured[self.last]+=self.table
        self.table=[];s=self.sweeps[:]
        prim={'7':21,'6':18,'A':16,'5':15,'4':14,'3':13,'2':12,'J':10,'Q':10,'K':10}
        vals=[]
        for h in self.captured:
            groups=[[prim[c[0]] for c in h if c[1]==suit] for suit in SUITS];vals.append(sum(max(g) for g in groups) if all(groups) else -1)
        for vs in ([len(h) for h in self.captured],[sum(c[1]=='D' for c in h) for h in self.captured],vals):
            best=self.best(vs)
            if len(best)==1 and vs[best[0]]>=0:s[best[0]]+=1
        for i,h in enumerate(self.captured):s[i]+=int('7D' in h)
        for i in range(self.n):self.points[i]+=s[self.team(i)]
        if max(self.points)>=11 and len({self.team(i) for i in self.best(self.points)})==1:self.end(self.best(self.points))
        else:self.start()
    def public(self):return {'Captures':list(map(len,self.captured)),'Scopas':self.sweeps,'Last capture team':None if self.last is None else self.last+1}
