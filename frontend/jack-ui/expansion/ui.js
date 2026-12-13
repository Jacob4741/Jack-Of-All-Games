/* Variable-seat casual games. No client-generated cards or scores. */
(()=>{'use strict';
const R=window.JACK_EXPANSION_RULES;
const controls=window.JACK_GAME_CONTROLS;
let bidChoice={key:'',level:null,mode:null};
const base=(window.DECK_API||'').replace(/\/$/,'')+'/api/expansion';
const el=(tag,text,cls)=>{const e=document.createElement(tag);if(text!==undefined)e.textContent=text;if(cls)e.className=cls;return e};
const box=(tag,children,cls)=>{const e=el(tag,undefined,cls);e.append(...children);return e};
const b=(text,fn,cls='jack-secondary')=>{const e=el('button',text,cls);e.type='button';e.onclick=fn;return e};
const panel=(title,...children)=>box('section',[el('h2',title),...children],'panel expansion-panel');
const details=(kind)=>{const d=el('details',undefined,'panel expansion-rules');const r=R[kind];d.append(el('summary','How to play — rules and variations'),el('p',r.summary),el('strong','Digital implementation notes'),el('p',r.implementation,'expansion-note'),el('div',r.rules,'expansion-rule-text'));return d};
const request=async(path,body)=>{const r=await fetch(base+path,{credentials:'same-origin',...(body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})});let d;try{d=await r.json()}catch{throw Error('Server response unavailable')}if(!r.ok){const e=Error(typeof d.detail==='string'?d.detail:'Request failed');e.status=r.status;throw e}return d};
let previousVisual=null;let page,owner=null,data=null,timer=null,busy=false,polling=false,serial=0,key='',chosen=[],notice=null,lastError='',returnToPlay=()=>{},historyData=[],boardSelection=null;
const sessionKey='jackExpansionRoom';
function save(){if(data&&owner)sessionStorage.setItem(sessionKey,JSON.stringify({code:data.code,owner}));else sessionStorage.removeItem(sessionKey)}
function stop(){bidChoice={key:'',level:null,mode:null};window.JACK_AUDIO?.stopExpansion();previousVisual=null;clearTimeout(timer);timer=null;serial++;data=null;key='';chosen=[];boardSelection=null;busy=false;polling=false;save()}
function active(){return !!data}
function getSaved(id){try{const x=JSON.parse(sessionStorage.getItem(sessionKey)||'null');return x?.owner===id?x:null}catch{return null}}
function status(s){lastError=s;if(notice)notice.textContent=s}
function schedule(){clearTimeout(timer);if(data){const g=data.game;const cloud=window.JACK_CAPABILITIES?.serverless;const delay=!cloud?(data.kind==='speed'?250:800):document.hidden?5000:!g?3500:g.finished?10000:data.kind==='speed'?650:g.turn===data.seat?2500:1000;timer=setTimeout(poll,delay)}}
async function poll(){if(!data)return;const token=serial;if(busy||polling){schedule();return}polling=true;try{const d=await request('/state/'+encodeURIComponent(data.code));if(token!==serial)return;const next=JSON.stringify(d);data=d;if(next!==key){key=next;if(!page?.hidden)render()}if(lastError)status('')}catch(e){if(token===serial){status(e.message);if(e.status===401||e.status===404||e.status===403){stop();if(page&&!page.hidden)lobby(null)}}}finally{polling=false;if(token===serial)schedule()}}
function attach(p,a,back){page=p;owner=a?.id||null;returnToPlay=back;}
async function enter(kind,mode,count,code){if(busy)return;busy=true;status('Connecting…');try{const d=await request(mode==='join'?'/join':mode==='match'?'/match':'/create',mode==='join'?{code}:{game:kind,players:count,bots:mode==='bots',public:mode==='match'});data=d;key=JSON.stringify(data);chosen=[];boardSelection=null;save();status('');render();schedule()}catch(e){status(e.message)}finally{busy=false}}
function restore(p,a,back){attach(p,a,back);if(data){render();schedule();return true}const stored=getSaved(owner);if(stored){data={code:stored.code,kind:'',game:null};busy=true;const token=++serial;request('/state/'+stored.code).then(d=>{if(token!==serial)return;data=d;key=JSON.stringify(d);busy=false;render();schedule()}).catch(e=>{if(token!==serial)return;stop();lobby(null);status(e.message)});page.replaceChildren(el('p','Restoring your table…'));return true}return false}
async function open(p,a,kind,mode,count,code,back){if(data||busy)throw Error('Leave your current table first.');attach(p,a,back);busy=true;try{const d=await request(mode==='join'?'/join':mode==='match'?'/match':'/create',mode==='join'?{code}:{game:kind,players:count,bots:mode==='bots',public:mode==='match'||mode==='public'});data=d;key=JSON.stringify(d);chosen=[];boardSelection=null;save();status('');render();schedule()}finally{busy=false}}
function launch(p,a,kind,back){attach(p,a,back);if(data){render();schedule();return}lobby(kind)}
function lobby(kind){if(!page)return;page.replaceChildren(box('div',[el('h1','Return to game selection'),b('Back to games',returnToPlay)],'jack-pagehead'));notice=el('p',lastError||'Your table is no longer available. Choose a game to start a new one.','error');page.append(notice);}
async function send(path,body){if(busy||!data)return;const token=++serial;clearTimeout(timer);busy=true;try{const d=await request(path,{code:data.code,...body});if(token!==serial)return;data=d;chosen=[];boardSelection=null;key=JSON.stringify(d);status('');render()}catch(e){if(token===serial)status(e.message)}finally{if(token===serial){busy=false;schedule()}}}
async function leave(){if(busy||!data)return;if(data.game&&!data.game.finished&&!confirm('Leave this table? An unfinished match records a casual forfeit.'))return;++serial;clearTimeout(timer);busy=true;try{await request('/leave',{code:data.code});stop();status('');returnToPlay()}catch(e){if(e.status===404||e.status===403){stop();returnToPlay()}else status(e.message)}finally{busy=false;schedule()}}
function card(c,onClick,disabled=false,selected=false){let text=String(c),cls='expansion-card';const raw=text;if(/^[2-9TJQKA][SHDC]\d?$/.test(text)){cls+=/[HD]/.test(text)?' red':'';text=(text[0]==='T'?'10':text[0])+({S:'♠',H:'♥',D:'♦',C:'♣'})[text[1]]}else if(/^[RBYG]\d{2}\d$/.test(text)){cls+=' phase-'+text[0];text=text[0]+Number(text.slice(1,3))}else if(/^W\d$/.test(text))text='Wild';else if(/^X\d$/.test(text))text=data?.kind==='phase-10'?'Skip':'Joker';else if(data?.kind==='tichu'&&['M','G','P','Z'].includes(c))text=({M:'Mah Jong',G:'Dog',P:'Phoenix',Z:'Dragon'})[c];else if(c==='?'){text='🂠';cls+=' back'}const e=onClick?b(text,onClick,cls):el('span',text,cls);if(/^[2-9TJQKA][SHDC]\d?$/.test(raw)){e.replaceChildren(el('span',text,'jack-card-rank'),el('span',({S:'♠',H:'♥',D:'♦',C:'♣'})[raw[1]],'jack-card-suit'));}if(onClick){e.disabled=disabled;e.setAttribute('aria-pressed',String(selected));e.setAttribute('aria-label',text)}return e}
function format(v){if(v==null)return el('span','—');if(Array.isArray(v)){if(!v.length)return el('span','—');return box('div',v.map((x,i)=>typeof x==='string'&&(/^[2-9TJQKA][SHDC]\d?$/.test(x)||x==='?'||/^[RBYG]\d{2}\d$|^[WX]\d$/.test(x))?card(x):Array.isArray(x)?box('div',[el('small',` ${i+1} `),format(x)],'expansion-subgroup'):format(x)),'expansion-values')}if(typeof v==='object')return box('div',Object.entries(v).map(([k,x])=>box('div',[el('strong',k+': '),format(x)],'expansion-subgroup')),'expansion-values');return el('span',String(v))}
function scoreStrip(g){
 const rows=controls.scoreboard(data.kind,g,data.players.length);
 if(!rows.length)return null;
 const strip=el('section',undefined,'jack-live-scoreboard');
 strip.setAttribute('aria-label','Live team scores and bids');
 for(const r of rows){
   const names=r.members.map(i=>data.players[i]?.name||'Seat '+(i+1)).join(' & ');
   const title=data.players.length===4?r.name:names;
   const line=r.contract===null?r.total+' tricks':r.waiting?r.total+' tricks · '+r.contract+' bid so far':r.progress+' / '+r.contract+' contract tricks'+(r.total!==r.progress?' ('+r.total+' total)':'');
   strip.append(box('div',[el('strong',title),el('small',data.players.length===4?names:'Individual scoring'),el('span',r.points+' points','jack-live-points'),el('span',line),el('small',r.description)],'panel jack-live-score '+r.color));
 }
 return strip;
}
function hogBidMenu(actions,act,g){
 const key=data.code+':'+g.round+':'+g.phase+':'+g.turn;
 if(bidChoice.key!==key)bidChoice={key,level:null,mode:null};
 const available=actions.filter(a=>a.type==='bid');
 if(bidChoice.level!==null&&!available.some(a=>a.level===bidChoice.level))bidChoice.level=null;
 if(bidChoice.mode!==null&&!available.some(a=>a.mode===bidChoice.mode&&(bidChoice.level===null||a.level===bidChoice.level)))bidChoice.mode=null;
 const wrap=el('section',undefined,'jack-hog-bidding');wrap.setAttribute('aria-label','Choose your Hog It Pig It bid');
 wrap.append(el('h3','Place your bid'),el('p','Choose a level and a mode, then confirm. Pig It and Hog It remain available when legal.','muted'));
 const levels=el('div',undefined,'jack-bid-row');levels.setAttribute('role','group');levels.setAttribute('aria-label','Bid level');
 const specials=el('div',undefined,'jack-bid-row jack-bid-specials');specials.setAttribute('role','group');specials.setAttribute('aria-label','Special bids');
 const modes=el('div',undefined,'jack-bid-row');modes.setAttribute('role','group');modes.setAttribute('aria-label','Bid mode');
 const confirm=b('Confirm bid',()=>{const a=controls.legalBid(actions,bidChoice.level,bidChoice.mode);if(a)act(a)},'');
 const lb=[],mb=[];
 function update(){
   for(const [level,node] of lb){node.disabled=!available.some(a=>a.level===level);node.setAttribute('aria-pressed',String(bidChoice.level===level))}
   for(const [mode,node] of mb){node.disabled=!available.some(a=>a.mode===mode&&(bidChoice.level===null||a.level===bidChoice.level));node.setAttribute('aria-pressed',String(bidChoice.mode===mode))}
   const exact=controls.legalBid(actions,bidChoice.level,bidChoice.mode);
   confirm.disabled=!exact;confirm.textContent=exact?'Bid '+controls.levelName(bidChoice.level)+' · '+controls.modes[bidChoice.mode]:'Confirm bid';
 }
 for(const level of controls.levels){const node=b(controls.levelName(level),()=>{bidChoice.level=level;if(!controls.legalBid(actions,level,bidChoice.mode))bidChoice.mode=null;update()});lb.push([level,node]);(level<=6?levels:specials).append(node)}
 for(const mode of controls.modeOrder){const node=b(controls.modes[mode],()=>{bidChoice.mode=mode;update()});mb.push([mode,node]);modes.append(node)}
 const pass=actions.find(a=>a.type==='pass');
 const passButton=b('Pass',()=>{if(pass)act(pass)});passButton.disabled=!pass;
 wrap.append(el('strong','1. Bid level'),levels,specials,el('strong','2. High, low or trump suit'),modes,box('div',[confirm,passButton],'jack-bid-submit'));
 update();return wrap;
}
function render(){if(data?.community_game)R[data.kind]=data.community_game;if(!page||!data||!R[data.kind])return;const g=data.game,r=R[data.kind];const previousChat=page.querySelector('#expansion-chat-input')?.value||'';const opened=page.querySelector('.expansion-rules')?.open;const activeAction=page.querySelector('#expansion-action-select')?.value;const focused=document.activeElement===page.querySelector('#expansion-chat-input');const oldLog=page.querySelector('.jack-expansion-side ol');const oldScroll=oldLog?.scrollTop;const wasAtBottom=!oldLog||oldLog.scrollHeight-oldLog.clientHeight-oldLog.scrollTop<24;const previous=previousVisual;page.replaceChildren(box('div',[box('div',[el('h1',r.name),el('p',r.category+' · Casual table · '+data.code+(r.creator?' · Created by '+r.creator:''))]),b('Leave table',leave)],'jack-pagehead'));
 notice=el('p',lastError,'error');notice.setAttribute('role','status');page.append(notice);
 const appearance=window.JACK_TABLE_APPEARANCE;
 const teamCount=data.community_game?.teams?2:window.JACK_TABLES.teamCount(data.kind,data.players.length);
 const players=box('div',data.players.map((p,i)=>{
   const team=teamCount?i%teamCount:null;
   const color=team===0?'jack-team-purple':team===1?'jack-team-red':team===2?'jack-team-teal':'';
   const avatar=appearance?.avatar(p?.bot?'🤖':p?.avatar||['♠','♥','♣','♦'][i%4])||el('span',p?.bot?'🤖':'👤','jack-avatar');
   avatar.classList.add('jack-seat-icon');
   return box('section',[avatar,el('strong',p?p.name+(i===data.seat?' (you)':''):'Open seat'),el('small',(p?(p.bot?'AI opponent':p.online?'Online':'Offline'):'Waiting')+(team!==null?' · '+['Purple','Red','Teal'][team]+' Team':''),'muted'),...(g?[el('p','Score '+g.points[i]+' · '+g.counts[i]+' cards','muted')]:[]),...(g?.extra?.Tricks?[el('small',g.extra.Tricks[i]+' tricks','muted')]:[]),...(g?.extra?.Bids?.[i]!=null?[el('small',g.extra.Bids[i]===0?'Nil bid':'Bid '+g.extra.Bids[i],'muted')]:[]),...(g&&data.kind==='hog-it-pig-it'?[el('small','Bid: '+controls.bidLabel(g.extra?.['Player bids']?.[i]),'jack-player-bid')]:[])],'panel expansion-seat '+color+(g?.turn===i&&!g.finished?' current':''))
 }),'expansion-seats');
 const main=el('div',undefined,'jack-expansion-main'),side=el('aside',undefined,'jack-expansion-side');
 const workspace=box('div',[main,side],'jack-expansion-workspace');if(g){const strip=scoreStrip(g);if(strip)page.append(strip)}page.append(workspace);if(!g)main.append(players);
 if(!g){main.append(panel('Waiting room',el('p','Share table code '+data.code+' with signed-in friends.'),b('Copy code',()=>navigator.clipboard.writeText(data.code).catch(()=>status('Code: '+data.code))),...(data.host?[b('Start; fill open seats with bots',()=>send('/start',{}),'')]:[])))}else{
 const result=g.finished?(g.winners.length?g.winners.map(i=>data.players[i]?.name||'Seat '+(i+1)).join(', ')+' · Winner(s)':'Draw / no winner'):(g.actions.length?'Your move':g.turn===null?'Waiting for a legal move':'Waiting for '+(data.players[g.turn]?.name||'another player'));
 const actions=g.actions||[];if(boardSelection?.type==='card'&&!actions.some(a=>a.card===boardSelection.card||a.cards?.includes(boardSelection.card)||a.rank===boardSelection.card?.[0]||a.groups?.some(gr=>gr.cards?.includes(boardSelection.card))))boardSelection=null;
 const act=a=>send('/move',{action:a,revision:data.revision});const choose=s=>{boardSelection=s;render()};
 const layout=window.JACK_TABLES.render(data,card,format,boardSelection,choose,act);
 const omitted=new Set(layout.used||[]);if(data.kind==='hog-it-pig-it')omitted.add('Player bids');
 const extra=box('div',Object.entries(g.extra||{}).filter(([k])=>!omitted.has(k)).map(([k,v])=>box('section',[el('strong',k),format(v)],'expansion-extra')),'expansion-extras');
 const discard=panel('Table · '+g.phase+' · Round '+g.round,el('p',result),window.JACK_TABLES.seated(data,players,layout.board,card),extra);
 if(layout.hint)discard.append(el('p',layout.hint,'expansion-note'));
 const hand=panel(['slap-jack','egyptian-rat-slap','beggar-my-neighbor'].includes(data.kind)?'Your face-down pile':'Your cards');
 const passing=g.phase==='pass'&&actions.some(a=>a.type==='pass_cards');const multi=passing||(data.kind==='cheat'&&g.phase==='play'&&actions.length);
 const selectedCard=boardSelection?.type==='card'?boardSelection.card:null;
 const cardMoves=c=>controls.matches(actions,c);
 const sortable=['spades','hearts','euchre','hog-it-pig-it','rat','german-whist','pitch','whist','oh-hell','bridge','piquet','pinochle','kings-corner','crazy-eights','president','cheat','go-fish','gin-rummy','rummy','500','canasta','big-two','scopa','palace','ninety-nine','cribbage'].includes(data.kind)||data.community_game?.archetype==='trick_taking';
 const handCards=sortable?controls.sortedHand(g.hand,appearance?.preferences()?.handOrder,data.kind==='kings-corner'):g.hand;
 const direct=controls.directActions(actions,handCards,layout.chooseCard);
 hand.append(box('div',handCards.map(c=>{const matching=cardMoves(c);return card(c,()=>{if(multi){if(chosen.includes(c))chosen=chosen.filter(x=>x!==c);else if(chosen.length<(passing?3:4))chosen.push(c);render();return}if(matching.length===1&&!layout.chooseCard)act(matching[0]);else choose(selectedCard===c?null:{type:'card',card:c})},!multi&&!matching.length,multi?chosen.includes(c):selectedCard===c)}),'expansion-hand'));
 if(multi){const submit=b(passing?'Pass selected cards ('+chosen.length+'/3)':'Claim '+chosen.length+' selected card(s)',()=>{const action=passing?actions.find(a=>a.type==='pass_cards'&&a.cards.every(c=>chosen.includes(c))):{type:'claim',cards:chosen.slice()};if(action)send('/move',{action,revision:data.revision})},'');submit.disabled=passing?chosen.length!==3:!chosen.length;hand.append(submit)}
 else if(data.kind==='hog-it-pig-it'&&g.phase==='bid'&&actions.length){hand.append(hogBidMenu(actions,act,g));}
 else{
  const visible=(selectedCard?actions.filter(a=>cardMoves(selectedCard).includes(a)||(data.kind==='kings-corner'&&a.type==='end')):actions).filter(a=>!direct.has(a));
  if(selectedCard)hand.append(b('Clear selection',()=>choose(null)));
  const displayed=layout.handled?visible.filter(a=>!layout.handled(a)):visible;
  if(displayed.length&&displayed.length<=36)hand.append(box('div',displayed.map(a=>b(a.label,()=>act(a),'jack-secondary')),'expansion-actions'));
  else if(displayed.length){const select=el('select');select.id='expansion-action-select';select.setAttribute('aria-label','Choose legal action');for(const [i,a] of displayed.entries()){const o=el('option',a.label);o.value=i;select.append(o)}hand.append(box('div',[select,b('Play selected action',()=>act(displayed[Number(select.value)]),'')],'jack-tools'))}
  if(layout.handled&&data.kind!=='kings-corner'&&actions.some(a=>!direct.has(a))){const fallback=el('details');fallback.append(el('summary','All legal moves (alternative controls)'));const list=el('select');const alternatives=actions.filter(a=>!direct.has(a));alternatives.forEach((a,i)=>{const o=el('option',a.label);o.value=i;list.append(o)});if(alternatives.length)fallback.append(list,b('Play selected move',()=>act(alternatives[Number(list.value)])));hand.append(fallback)}
 }
 if(g.finished){const award=el('div');hand.append(award);window.JACK_SOLANA?.mountExpansion(award,data.match_id);hand.append(b('Return to game selection',leave,''));}main.append(discard,hand);
 const listen=b('▶ Listen',()=>{});listen.disabled=!g.events.length;
 const auto=el('input');auto.type='checkbox';const audioPrefs=appearance?.preferences()||{};auto.checked=!!audioPrefs.autoVoice&&!audioPrefs.muteAll&&!audioPrefs.muteVoice;auto.onchange=()=>appearance?.setting('autoVoice',auto.checked);
 const toggle=box('label',[auto,document.createTextNode('Narrate trick wins, challenges and results')],'voice-toggle');
 const log=box('ol',g.events.map((e,i)=>{const li=el('li',e);li.tabIndex=0;li.setAttribute('role','button');li.title='Listen from this event';li.onclick=()=>window.JACK_AUDIO?.readExpansion(data,i);li.onkeydown=ev=>{if(ev.key==='Enter'||ev.key===' '){ev.preventDefault();li.onclick()}};return li}),'expansion-log');
 const logPanel=panel('Game log',listen,toggle,log);side.append(logPanel);window.JACK_AUDIO?.attachExpansion(listen,()=>data);if(!g.events.length)listen.disabled=true;log.scrollTop=wasAtBottom?log.scrollHeight:(oldScroll||0);
 }
 const chat=box('div',data.chat.map(x=>el('p',x.name+': '+x.text)),'expansion-log');const chatInput=el('input');chatInput.id='expansion-chat-input';chatInput.maxLength=240;chatInput.placeholder='Send a message';chatInput.value=previousChat;const chatForm=box('form',[chatInput,el('button','Send')],'jack-tools');chatForm.onsubmit=e=>{e.preventDefault();const text=chatInput.value.trim();if(text){chatInput.value='';send('/chat',{text})}};side.append(panel('Table chat',chat,chatForm,el('small','Keep it friendly. No private hand information.','muted')));chat.scrollTop=chat.scrollHeight;if(focused){chatInput.focus({preventScroll:true});chatInput.setSelectionRange(chatInput.value.length,chatInput.value.length)}
 const how=details(data.kind);how.open=!!opened;main.append(how);if(g&&!page.hidden)visualFeedback(g,previous);
}
function visualFeedback(g,previous){
 const next={code:data.code,round:g.round,events:g.event_total||0,table:JSON.stringify(g.table),revision:data.revision};previousVisual=next;
 const fresh=!previous||previous.code!==next.code||previous.round!==next.round;
 const changed=!!previous&&previous.code===next.code&&next.events>previous.events;
 if(!fresh&&!changed)return;
 const appearance=window.JACK_TABLE_APPEARANCE;appearance?.sound(fresh);
 const p=appearance?.preferences()||{};
 if(!p.reduced&&!matchMedia('(prefers-reduced-motion: reduce)').matches){
  const nodes=fresh?page.querySelectorAll('.expansion-hand .expansion-card,.jt-opponent-cards .expansion-card'):page.querySelectorAll('.jack-felt-played,.jt-board .jt-cards .expansion-card');
  [...nodes].slice(0,fresh?40:10).forEach((node,i)=>node.animate?.([{transform:'translateY('+(fresh?-22:10)+'px) scale(.88)',opacity:.35},{transform:'none',opacity:1}],{duration:260,delay:fresh?i*23:0,fill:'backwards',easing:'ease-out'}));
 }
 if(changed&&p.autoVoice&&!p.muteAll&&!p.muteVoice){const start=Math.max(0,g.events.length-(next.events-previous.events));for(let i=g.events.length-1;i>=start;i--){if(/won the trick|challenge|match complete|wins|winner/i.test(g.events[i])){window.JACK_AUDIO?.readExpansion(data,i,true);break}}}
}
function applyCatalog(catalog){for(let i=catalog.length-1;i>=0;i--)if(catalog[i].id==='scat')catalog.splice(i,1);if(!catalog.some(x=>x.id==='trash'))catalog.push({id:'trash',name:'Trash',icon:'A→10',level:1,min:2,max:6,teams:false,status:'planned'});for(const x of catalog){const r=R[x.id];if(!r)continue;x.name=r.name;x.category=r.category;x.playerCounts=r.counts;x.min=Math.min(...r.counts);x.max=Math.max(...r.counts);x.lesson=r.summary;x.documentRules=true;if(x.status==='planned')x.status='expansion';if(['hog-it-pig-it','canasta','bridge','whist','tichu'].includes(x.id))x.teams=true;if(x.id==='memory')x.playerCounts=[1,...r.counts]}const i=catalog.findIndex(x=>x.id==='cadillac');if(i>=0)catalog.splice(i,1);const cheat=catalog.find(x=>x.id==='cheat');if(cheat)cheat.name='Cheat'}
window.JACK_EXPANSION={open,launch,restore,active,render,applyCatalog,details,leave,clear:stop};
})();
