'use strict';
const $=id=>document.getElementById(id), API=(window.DECK_API||'').replace(/\/$/,'');
const games={spades:['Spades','♠','Teamwork & planning'],hearts:['Hearts','♥','Adaptability & awareness'],euchre:['Euchre','♣','Cooperation & risk'],cheat:['Cheat','♦','Evaluating claims']};
const tutorialRules={spades:'Bid 1–13; no nil or bag penalties in this guided tutorial.',hearts:'Guided tutorial skips passing; follow suit and avoid penalty cards.',euchre:'Guided tutorial uses direct trump selection; no loners.'};
const rules={spades:'Bid nil (0) or 1–13 tricks, then follow suit. Spades are trump; lead them only once broken or if you have no other suit. Seats 1 & 3 are partners, as are 2 & 4. Meet your combined bid for 10 points per bid trick plus 1 per overtrick. Miss it and lose 10 per bid trick. Play to 500 points. Highest score wins; ties continue. Nil earns +100 or −100; failed nil tricks count as bags, not toward partner’s contract. Each 10 bags costs 100 points.',hearts:'Avoid capturing hearts (1 point each) and the queen of spades (13 points). Lowest score wins. Start with 2♣, follow suit, and do not lead hearts until broken unless you have only hearts. Capturing all 26 points gives the others 26. Pass three cards left, right, across, then hold. Play until someone reaches 100. Lowest total wins; a tie for lowest continues.',euchre:'Five cards each from the 9–A deck. Order up the exposed card or pass. Dealer picks up and discards if ordered. In round two call another suit or pass; all pass redeals. Follow suit; the jack of trump and jack of its color are the highest trump cards. Partners sit opposite. Calling team needs 3 tricks; 5 earns 2 points, failure gives opponents 2. Deal until one team reaches 10. Go alone for a four-point sweep; play starts left of dealer, skipping the inactive partner.',cheat:'Play one face-down card claiming the displayed rank, starting at 2 and cycling up to ace. The next player can challenge the last claim or play the next rank. A wrong claim sends the pile to the claimant; a truthful claim sends it to the challenger. First to empty their hand wins if the final claim survives. Only the next player can challenge.'};
const suits={S:'♠',H:'♥',D:'♦',C:'♣'};let selected='spades',session=null,ws=null,state=null,autoStart=false,reported=false,reportData=null,retry=null,audio=null,leaving=false,lastSpoken=0;
function el(tag,text,cls){const x=document.createElement(tag);if(text!==undefined)x.textContent=text;if(cls)x.className=cls;return x;}
function show(id){for(const s of ['home','room','dashboard'])$(s).hidden=s!==id;}
function error(message){$(session?'roomError':'homeError').textContent=message;}
// Jack coach identity is a private browser credential, not a username.
function jackCoachIdentity(){
  try {
    const key='jackCoachIdentityV1'; let id=localStorage.getItem(key);
    if(!/^[0-9a-f]{64}$/.test(id||'')){
      id=Array.from(crypto.getRandomValues(new Uint8Array(32)),b=>b.toString(16).padStart(2,'0')).join('');
      localStorage.setItem(key,id);
    }
    return id;
  } catch { return ''; }
}
async function api(path,body){
if(['/api/create','/api/join','/api/match'].includes(path)) body={...body,coach_identity:jackCoachIdentity()};
const res=await fetch(API+path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});if(!res.ok){let m;try{m=(await res.json()).detail}catch{}throw Error(typeof m==='string'?m:'Request failed: '+res.status);}return res;}
function auth(extra={}){return {code:session.code,token:session.token,...extra};}
function send(msg){if(ws?.readyState===1)ws.send(JSON.stringify(msg));else error('Disconnected. Reconnecting…');}
function choices(){const box=$('games');box.replaceChildren();for(const [key,[name,suit,lesson]] of Object.entries(games)){const b=el('button',undefined,'game-choice');b.setAttribute('aria-pressed',String(key===selected));b.append(el('span',suit,'suit'),el('strong',name),el('small',lesson));b.onclick=()=>{selected=key;choices()};box.append(b);}}
choices();$('name').value=localStorage.getItem('deckName')||'';
async function enter(path,solo=false){try{error('');const name=$('name').value.trim()||'Player';localStorage.setItem('deckName',name);const response=await api(path,{name,game:selected,difficulty:$('difficulty').value,code:$('code').value.trim()});session=await response.json();sessionStorage.setItem('deckSession',JSON.stringify(session));autoStart=solo;reported=false;reportData=null;state=null;leaving=false;lastSpoken=0;$('reportPanel').hidden=true;window.JACK_LEARNING?.reportDetails(null);$('reportText').textContent='';$('roomError').textContent='';show('room');connect();}catch(e){error(e.message);}}
$('create').onclick=()=>enter('/api/create');$('solo').onclick=()=>enter('/api/create',true);$('match').onclick=()=>enter('/api/match');$('join').onclick=()=>enter('/api/join');

window.JACK_CAPABILITIES=null;
const readJackCapabilities=()=>fetch(API+'/api/health',{cache:'no-store',credentials:'same-origin'}).then(r=>{if(!r.ok)throw Error('Could not read server capabilities');return r.json()}).then(data=>(window.JACK_CAPABILITIES=data)).catch(()=>null);
const jackCapabilities=readJackCapabilities();

// A WebSocket-shaped adapter keeps existing game rendering, coaching and ranked UI unchanged.
// The server remains authoritative. Never retry a move automatically after an uncertain write.
class JackPollSocket{
 constructor(room){
  this.room={...room};this.readyState=0;this.closed=false;this.timer=null;this.revision=0;this.snapshot=null;this.chain=Promise.resolve();this.pending=0;this.errors=0;
  setTimeout(()=>{if(!this.closed){this.readyState=1;this.onopen?.()}},0);
 }
 emit(data){if(!this.closed)this.onmessage?.({data:JSON.stringify(data)})}
 delay(){
  if(this.errors)return Math.min(12000,1800*2**Math.min(this.errors,3));
  if(document.hidden)return 5000;
  const g=this.snapshot?.game;
  if(!g)return 3500;
  if(g.finished)return this.snapshot.ranked&&!this.snapshot.ranked_result?.length?3500:10000;
  if(this.snapshot.tutorial)return 5000;
  return this.snapshot.players[g.turn]?.bot?1000:g.turn===this.snapshot.seat?3000:2000;
 }
 schedule(){
  clearTimeout(this.timer);
  if(!this.closed&&this.pending===0)this.timer=setTimeout(()=>this.enqueue(null),this.delay());
 }
 async request(msg,revision){
  const res=await fetch(API+'/api/room/'+(msg?'action':'state'),{method:'POST',credentials:'same-origin',cache:'no-store',headers:{'Content-Type':'application/json'},body:JSON.stringify({code:this.room.code,token:this.room.token,...(msg?{message:msg,revision}:{})})});
  const data=await res.json().catch(()=>({}));
  if(!res.ok){
   const err=new Error(typeof data.detail==='string'?data.detail:'Table request failed: '+res.status);err.status=res.status;throw err;
  }
  if(data.type==='state'){
   this.revision=data.revision;const changed=JSON.stringify(data)!==JSON.stringify(this.snapshot);this.snapshot=data;
   if(changed)this.emit(data);
   if(data.action_error)this.emit({type:'error',message:data.action_error});
  }
 }
 enqueue(msg){
  clearTimeout(this.timer);this.pending++;const revision=this.revision;
  this.chain=this.chain.then(async()=>{
   if(this.closed&&msg?.type!=='leave')return;
   try{await this.request(msg,revision);this.errors=0}
   catch(e){
    this.errors++;
    if(!this.closed){
     this.emit({type:'error',message:(msg?'Action not confirmed. Refreshing table. ':'')+e.message});
     if([401,403,404].includes(e.status)){this.close(1008)}
    }
   }
  }).finally(()=>{this.pending--;this.schedule()});
 }
 send(raw){if(this.closed)return;const msg=JSON.parse(raw);this.enqueue(msg.type?msg:null)}
 close(code=1000){if(this.closed)return;this.closed=true;this.readyState=3;clearTimeout(this.timer);this.onclose?.({code})}
}

async function connect(){if(!session||leaving)return;const current=session;await jackCapabilities;if(!window.JACK_CAPABILITIES)await readJackCapabilities();if(current!==session||leaving)return;if(!window.JACK_CAPABILITIES){error('Unable to read server configuration. Reconnecting…');clearTimeout(retry);retry=setTimeout(connect,2500);return;}const base=API||location.origin;const socket=window.JACK_CAPABILITIES?.room_transport==='http'?new JackPollSocket(session):new WebSocket(base.replace(/^http/,'ws')+'/ws/'+session.code);ws=socket;socket.onopen=()=>socket.send(JSON.stringify({token:session.token}));socket.onmessage=e=>{if(ws!==socket)return;const m=JSON.parse(e.data);if(m.type==='error'){error(m.message);return}if(m.type==='state'){state=m;render();const events=m.game?.events||[];const latest=events.at(-1);if(latest&&latest.seq>lastSpoken){const event=events.filter(e=>e.seq>lastSpoken&&['trick','challenge','finish'].includes(e.kind)).at(-1);lastSpoken=latest.seq;if(event&&$('autoVoice').checked)narrate(event.text,event.seq);}if(autoStart&&!m.game){autoStart=false;send({type:'start'});}if(m.game?.finished&&!m.tutorial&&!reported&&!m.rank_reason&&(!m.ranked||m.ranked_result?.length)){reported=true;getReport();}}};socket.onclose=e=>{if(ws!==socket||!session||leaving)return;if(e.code===1008){error('Connection rejected. Check backend origin configuration.');return;}error('Connection closed. Reconnecting…');clearTimeout(retry);retry=setTimeout(connect,1800);};socket.onerror=()=>error('Unable to connect to game server.');}
$('start').onclick=()=>send({type:'start'});$('copy').onclick=async()=>{try{await navigator.clipboard.writeText(session.code);$('copy').textContent='Copied!';setTimeout(()=>$('copy').textContent='Copy code',1500)}catch{error('Room code: '+session.code)}};
$('leave').onclick=()=>{if(session&&state?.game&&!state.game.finished&&!confirm('Leave this game? Your account records a forfeit. Ranked forfeits cost 32 RP and end the match.'))return;leaving=true;send({type:'leave'});const old=ws;ws=null;setTimeout(()=>old?.close(),200);clearTimeout(retry);session=null;state=null;sessionStorage.removeItem('deckSession');show('home');};
$('chatForm').onsubmit=e=>{e.preventDefault();const text=$('chatInput').value.trim();if(text)send({type:'chat',text});$('chatInput').value='';};
function playerName(i){return state.players[i]?.name||`Seat ${i+1}`;}
function card(c,action){const x=el(action?'button':'div',undefined,'card'+('HD'.includes(c[1])?' red':''));const r=c[0]==='T'?'10':c[0];x.append(el('span',r+suits[c[1]]),el('span',suits[c[1]],'big'));if(action){x.setAttribute('aria-label','Play '+r+' '+suits[c[1]]);x.onclick=()=>send({type:'move',action});}return x;}
function render(){const {game:g,seat,players}=state;$('roomLabel').textContent=(state.public?'PUBLIC TABLE':'PRIVATE TABLE')+' · '+state.code;$('gameTitle').textContent=games[state.kind][0];$('rules').textContent=(state.tutorial&&tutorialRules[state.kind]||rules[state.kind])+(state.match_format==='quick'?' This quick match ends after one hand; ties are draws.':'');$('status').textContent=!g?'Share the room code or start with bots.':g.finished?(g.draw?'Match complete — draw.':'Match complete — '+g.winners.map(playerName).join(' & ')+' won.'):g.turn===seat?'Your turn!':playerName(g.turn)+"’s turn";$('start').textContent='Start / fill empty seats with AI';$('start').hidden=!!g||seat!==state.host;$('roomError').textContent='';$('players').replaceChildren();players.forEach((p,i)=>{const x=el('div',undefined,'player'+(g&&!g.finished&&g.turn===i?' active':''));x.append(el('b',p?p.name+(i===seat?' (you)':''):'Open seat'));let line=p?(p.bot?'AI · ':p.online?'Online · ':'Offline · '):'';if(['spades','euchre'].includes(state.kind))line+='Team '+(i%2+1)+' · ';if(g){line+=g.counts[i]+' cards';if(g.kind!=='cheat')line+=' · '+g.tricks[i]+' tricks';if(g.bids[i]!=null)line+=' · Bid '+g.bids[i];if(g.finished||g.kind==='hearts')line+=' · Score '+g.points[i];}x.append(el('span',line,'muted'));$('players').append(x);});
const table=$('table');table.replaceChildren();$('hand').replaceChildren();$('moveActions').replaceChildren();$('events').replaceChildren();if(!g){table.append(el('p','Waiting for players…'));}else{let info=g.phase==='pass_cards'?'Pass three cards '+({1:'left',3:'right',2:'across'}[g.pass_offset]||''):g.phase==='order'?'Order up or pass':g.phase==='call'?'Call a different suit or pass':g.phase==='discard'?'Dealer: discard one card':g.phase==='bid'?'Choose your trick bid':g.phase==='trump'?'Choose the trump suit':g.kind==='cheat'?'Next claim: '+g.claim_rank+' · '+g.pile_count+' cards in pile':g.trump?'Trump '+suits[g.trump]:'Follow the led suit';table.append(el('div',info,'center-info'));if(g.upcard){const x=el('div',undefined,'jack-upcard');x.append(card(g.upcard),el('span','Upcard'));table.append(x)}const visible=g.table.length?g.table:g.last_trick;for(const [i,c] of visible){const x=el('div',undefined,'played');x.append(card(c),el('span',playerName(i)));table.append(x);}if(g.kind==='cheat')table.append(el('div','🂠','card'));if(!visible.length&&g.kind!=='cheat')table.append(el('p',g.finished?'Round complete':'Waiting for the next play'));
for(const a of g.actions.filter(x=>!['play','discard','pass_cards'].includes(x.type))){const b=el('button',a.type==='bid'?(a.value===0?'Nil (0)':String(a.value)):a.type==='call'?(g.phase==='order'?'Order up ':'Call ')+suits[a.suit]+(a.alone?' alone':''):a.type==='pass'?'Pass':a.type==='trump'?suits[a.suit]:a.type==='challenge'?'Call BS!':'Accept claim');b.onclick=()=>send({type:'move',action:a});$('moveActions').append(b);}
if(g.phase==='pass_cards'&&g.actions.length){
 const picked=new Set(),submit=el('button','Pass selected cards (0/3)');submit.disabled=true;
 for(const c of g.hand){const x=card(c,{type:'play',card:c});x.setAttribute('aria-pressed','false');x.onclick=()=>{if(picked.has(c))picked.delete(c);else if(picked.size<3)picked.add(c);x.setAttribute('aria-pressed',String(picked.has(c)));submit.textContent='Pass selected cards ('+picked.size+'/3)';submit.disabled=picked.size!==3};$('hand').append(x)}
 submit.onclick=()=>{const a=g.actions.find(a=>a.type==='pass_cards'&&a.cards.every(c=>picked.has(c)));if(a)send({type:'move',action:a})};$('moveActions').append(submit)
}else for(const c of g.hand){const a=g.actions.find(x=>['play','discard'].includes(x.type)&&x.card===c);const x=card(c,a||{type:'play',card:c});x.disabled=!a;$('hand').append(x);}
for(const e of g.events){$('events').append(el('li',e.text));}$('events').scrollTop=$('events').scrollHeight;}
$('chatLog').replaceChildren();for(const m of state.chat){const p=el('p');p.append(el('strong',m.name+': '),document.createTextNode(m.text));$('chatLog').append(p);}$('chatLog').scrollTop=$('chatLog').scrollHeight;}
function journalKey(){const id=sessionStorage.getItem('jackAccountId');return id?'deckHistory:'+id:'deckHistory'}
function journal(){try{return JSON.parse(localStorage.getItem(journalKey())||'[]')}catch{return []}}
async function getReport(){const current=session;try{$('reportPanel').hidden=false;$('reportText').textContent='Preparing your reflection…';const data=await (await api('/api/report',auth())).json();if(session!==current)return;reportData=data;$('reportText').textContent=data.text;$('reportSource').textContent='Coach: '+data.source+(data.history_status==='available'?' · '+data.history_rounds+' prior '+(data.history_rounds===1?'round':'rounds')+' found':data.history_status?' · History unavailable':'');const old=journal();if(!old.some(x=>x.room===data.room))localStorage.setItem(journalKey(),JSON.stringify([{...data,date:new Date().toISOString()},...old].slice(0,100)));}catch(e){if(session===current){reported=false;$('reportText').textContent=e.message;}}}
async function narrate(text,event){try{audio?.pause();window.speechSynthesis?.cancel();const res=await api('/api/voice',auth(event==null?{}:{event}));const url=URL.createObjectURL(await res.blob());audio=new Audio(url);audio.onended=()=>URL.revokeObjectURL(url);await audio.play();}catch(e){error('ElevenLabs narration is unavailable. Press Listen to retry.');}}
$('listenEvent').onclick=()=>{const e=state?.game?.events.at(-1);if(e)narrate(e.text,e.seq);};$('listenReport').onclick=()=>{if(reportData)narrate(reportData.text);};
$('dashboardBtn').onclick=()=>{const history=journal();show('dashboard');$('stats').replaceChildren();for(const [label,value] of [['Rounds played',history.length],['Rounds won',history.filter(x=>x.won).length],['Game types',new Set(history.map(x=>x.game)).size]]){const x=el('div',undefined,'panel');x.append(el('p',label,'muted'),el('h2',String(value)));$('stats').append(x);}$('history').replaceChildren();for(const h of history){const x=el('div',undefined,'panel');x.append(el('h3',games[h.game][0]+' · '+(h.won?'Win':'Practice')),el('p',new Date(h.date).toLocaleString(),'muted'),el('p',h.text,'report'));$('history').append(x);}if(!history.length)$('history').append(el('p','Finish a round to start your learning journal.'));};$('back').onclick=()=>show(session?'room':'home');
try{const saved=JSON.parse(sessionStorage.getItem('deckSession')||'null');if(saved){session=saved;show('room');connect();}}catch{}
