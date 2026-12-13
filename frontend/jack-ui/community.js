/* Community catalog and private design studio. No generated HTML or executable code. */
(()=>{'use strict';
const el=(t,s,c)=>{const e=document.createElement(t);if(s!==undefined)e.textContent=s;if(c)e.className=c;return e};
const box=(t,children,c)=>{const e=el(t,undefined,c);e.append(...children);return e};
const b=(s,f,c='jack-secondary')=>{const e=el('button',s,c);e.type='button';e.onclick=f;return e};
const field=(s,e)=>box('label',[el('span',s),e],'jack-community-field');
const base=(window.DECK_API||'').replace(/\/$/,'')+'/api/community';
async function req(path,body){const r=await fetch(base+path,{credentials:'same-origin',cache:'no-store',...(body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})});const d=await r.json();if(!r.ok)throw Error(typeof d.detail==='string'?d.detail:'Request rejected. Check your fields and try again.');return d}
let generation=0;
function render(page,account,login,openGame){
 const epoch=++generation,alive=()=>epoch===generation&&!page.hidden;
 let mode='home',draft=null,reply='',simulation=null,busy=false,offset=0;
 const title=el('input'),count=el('select'),description=el('textarea');
 title.maxLength=60;title.placeholder='Name your game';description.maxLength=2500;description.rows=6;description.placeholder='Describe dealing, turns, scoring and how to win.';
 for(let i=2;i<=6;i++){const opt=el('option',i+' players');opt.value=String(i);count.append(opt)}count.value='4';
 const content=el('div'),status=el('p',undefined,'jack-section-note');
 const nav=box('div',[b('Browse games',()=>browse()),b('Create game',()=>create())],'jack-tools');
 page.replaceChildren(el('h1','Community'),el('p','Discover games made by other players, or build your own using the free rule designer. Optional AI generation can be enabled by the host.'),nav,status,content);
 content.append(box('div',[b('♠ Browse community games',()=>browse(),'jack-mode'),b('✦ Create a game',()=>create(),'jack-mode')],'jack-dialog-grid'));
 function meta(g){window.JACK_EXPANSION_RULES[g.id]=g;return {id:g.id,name:g.name,creator:g.creator,icon:'♣',level:0,min:g.counts[0],max:g.counts[0],playerCounts:g.counts,teams:g.teams,status:'expansion',documentRules:true,category:g.category,lesson:g.summary}}
 async function browse(){
  if(busy)return;mode='browse';status.textContent='Loading games…';content.replaceChildren();
  const search=el('input');search.placeholder='Search title or creator';const grid=el('div',undefined,'jack-catalog jack-compact-catalog');
  const type=el('select');for(const [v,t] of [['','All game types'],['trick_taking','Trick taking'],['shedding','Shedding']]){const o=el('option',t);o.value=v;type.append(o)}
  let games=[],more=false,queryVersion=0;const next=b('Next page',()=>load(offset+50)),prev=b('Previous page',()=>load(Math.max(0,offset-50)));
  function draw(){grid.replaceChildren();const B=window.JACK_BROWSER,stars=B.favorites(account?.id||null);
   for(const g of [...games].sort((a,z)=>Number(stars.has(z.id))-Number(stars.has(a.id))||a.name.localeCompare(z.name))){
    const tile=b('',()=>openGame(meta(g)),'jack-tile expansion');tile.append(el('span','♣','jack-symbol'),el('strong',g.name),box('div',[el('small',g.category),el('small',g.counts[0]+' players'),el('small','Created by '+g.creator)],'jack-tile-tags'));
    const star=b(stars.has(g.id)?'★':'☆',()=>{B.toggle(account?.id||null,g.id);draw()},'jack-favorite-star');star.setAttribute('aria-label','Favorite '+g.name);star.setAttribute('aria-pressed',String(stars.has(g.id)));grid.append(box('div',[tile,star],'jack-tile-wrap'));
   }
   if(!grid.children.length)grid.append(el('p','No published games match this page. Try creating one!'));
   next.disabled=!more;prev.disabled=offset===0;
  }
  async function load(at){const v=++queryVersion;status.textContent='Loading games…';try{const d=await req('/catalog?offset='+at+'&q='+encodeURIComponent(search.value)+'&archetype='+encodeURIComponent(type.value));if(!alive()||mode!=='browse'||v!==queryVersion)return;offset=at;games=d.games;more=d.more;status.textContent='Page '+(offset/50+1)+' · '+games.length+' games';draw()}catch(e){if(alive()&&mode==='browse'&&v===queryVersion)status.textContent=e.message}}
  search.onkeydown=e=>{if(e.key==='Enter')load(0)};type.onchange=()=>load(0);content.append(box('div',[search,type,b('Search',()=>load(0))],'jack-tools'),grid,box('div',[prev,next],'jack-tools'));await load(0);
 }
 async function create(){
  if(busy)return;mode='create';status.textContent='';
  if(!account){content.replaceChildren(el('p','Sign in to save drafts and publish games.'),b('Sign in',login));return}
  draft=null;reply='';simulation=null;title.value='';description.value='';count.value='4';studio();
  try{const d=await req('/drafts');if(!alive()||mode!=='create'||draft||busy||title.value||description.value)return;if(d.games.length){const saved=box('section',[el('h2','Your private drafts')],'panel');for(const g of d.games)saved.append(b(g.name+' · revision '+g.revision,()=>{draft=g;title.value=g.name;count.value=String(g.counts[0]);description.value=g.spec?.description||'';reply='Saved draft';simulation=null;studio()}));content.prepend(saved)}}catch(e){if(alive())status.textContent=e.message}
 }
 function studio(){
  content.replaceChildren();status.textContent='';
  const design=b(draft?'Revise design':'Generate game',async()=>{
   if(busy)return;
   if(title.value.trim().length<2||description.value.trim().length<4){status.textContent='Enter a title and a description or revision request.';return}
   busy=true;setBusy(true);status.textContent='Mastra is designing and checking your game…';
   try{const d=await req('/design',{title:title.value.trim(),players:Number(count.value),description:description.value.trim(),draft_id:draft?.id||null,revision:draft?.revision||0});if(!alive())return;reply=d.reply;if(d.game){draft=d.game;simulation=d.simulation;description.value=draft.spec?.description||''}studio();if(!d.game)status.textContent='No new design produced. Your previous draft is unchanged.'}catch(e){if(alive())status.textContent=e.message}finally{busy=false;if(alive())setBusy(false)}
  },'jack-mode');
  const original=draft?.spec||{archetype:'trick_taking',min_rank:'2',suits:['S','H','D','C'],hand_size:5,rounds:1,trump_mode:'none',follow_suit:true,must_break_trump:false,teams:false,points_per_trick:1,point_cards:{},lowest_score_wins:false,match_rule:'suit_or_rank',wild_ranks:[],skip_ranks:[],reverse_ranks:[],draw_two_ranks:[],draw_penalty:1};
  function choice(options,value){const node=el('select');for(const [v,t] of options){const o=el('option',t);o.value=v;node.append(o)}node.value=String(value);return node}
  function number(value,min,max){const node=el('input');node.type='number';node.min=min;node.max=max;node.value=value;return node}
  function toggle(value){const node=el('input');node.type='checkbox';node.checked=!!value;return node}
  const archetype=choice([['trick_taking','Trick taking'],['shedding','Shedding']],original.archetype);
  const handSize=number(original.hand_size,1,13),rounds=number(original.rounds,1,5),points=number(original.points_per_trick, -20,50);
  const trump=choice([['none','No trump'],['caller_chooses','Caller chooses'],['S','Spades'],['H','Hearts'],['C','Clubs'],['D','Diamonds']],original.trump_mode);
  const follow=toggle(original.follow_suit),teams=toggle(original.teams),lowest=toggle(original.lowest_score_wins),breakTrump=toggle(original.must_break_trump);
  const match=choice([['suit_or_rank','Match suit or rank'],['higher_or_equal_rank','Higher or equal rank'],['same_suit_only','Match suit only']],original.match_rule);
  const advanced=el('textarea');advanced.rows=5;advanced.value=JSON.stringify({min_rank:original.min_rank,suits:original.suits,point_cards:original.point_cards,wild_ranks:original.wild_ranks,skip_ranks:original.skip_ranks,reverse_ranks:original.reverse_ranks,draw_two_ranks:original.draw_two_ranks,draw_penalty:original.draw_penalty},null,2);
  const advancedBox=el('details');advancedBox.append(el('summary','Advanced rules (optional JSON)'),advanced);
  const trickFields=box('div',[field('Hands per match',rounds),field('Trump',trump),field('Follow suit',follow),field('Break trump before leading',breakTrump),field('Four-player teams',teams),field('Points per trick',points),field('Lowest score wins',lowest)],'jack-community-field');
  const shedFields=box('div',[field('Matching rule',match)],'jack-community-field');
  function toggleRules(){const trick=archetype.value==='trick_taking';trickFields.hidden=!trick;shedFields.hidden=trick;teams.disabled=!trick||count.value!=='4';if(teams.disabled)teams.checked=false}
  archetype.onchange=toggleRules;count.onchange=toggleRules;toggleRules();
  const manual=b('Validate and save manual design',async()=>{
   if(busy)return;
   if(title.value.trim().length<2||description.value.trim().length<4){status.textContent='Enter a title and a description of at least four characters.';return}
   let extra;
   try{extra=JSON.parse(advanced.value);if(!extra||typeof extra!=='object'||Array.isArray(extra))throw Error()}catch{status.textContent='Advanced rules must be a JSON object.';return}
   const trick=archetype.value==='trick_taking';
   const spec={...extra,name:title.value.trim(),description:description.value.trim().slice(0,240),players:Number(count.value),archetype:archetype.value,hand_size:Number(handSize.value),rounds:trick?Number(rounds.value):1,trump_mode:trick?trump.value:'none',follow_suit:follow.checked,must_break_trump:trick&&breakTrump.checked,teams:trick&&teams.checked,points_per_trick:Number(points.value),lowest_score_wins:lowest.checked,match_rule:match.value};
   busy=true;setBusy(true);status.textContent='Validating rules and simulating games…';
   try{const d=await req('/manual',{spec,draft_id:draft?.id||null,revision:draft?.revision||0});if(!alive())return;draft=d.game;reply=d.reply;simulation=d.simulation;description.value=draft.spec.description;studio()}catch(e){if(alive())status.textContent=e.message}finally{busy=false;if(alive())setBusy(false)}
  },'jack-mode');
  const form=box('section',[el('h2',draft?'Revise your game':'Create a game'),field('Title',title),field('Number of players',count),field('Description',description),el('p','Free manual designer: choose explicit rules, then validate and simulate your design before publishing.','jack-section-note'),field('Game type',archetype),field('Cards per player',handSize),trickFields,shedFields,advancedBox,manual,...(window.JACK_CAPABILITIES?.mastra?[el('h3','Optional AI-assisted design'),el('p','Enter a natural-language request in the description field.'),design]:[])],'panel jack-community-studio');
  content.append(form);if(reply)content.append(box('section',[el('h2','Jack’s design feedback'),el('p',reply)],'panel'));
  if(!draft)return;
  const preview=box('section',[el('h2',draft.name),el('p','Created by '+account.name+' · '+draft.counts[0]+' players · '+draft.category),el('p',draft.summary),el('h3','Implemented rules'),el('p',draft.rules,'expansion-rule-text'),el('p',simulation?simulation.games_tested+' bot simulations finished; maximum '+simulation.max_actions+' actions.':'Saved validated draft. Rechecked before publication.')],'panel');
  const suits={S:'♠',H:'♥',D:'♦',C:'♣'};
  const face=c=>el('span',c==='?'?'♠':(c[0]==='T'?'10':c[0])+suits[c[1]],'jack-community-card'+(c==='?'?' back':/[HD]/.test(c[1])?' red':''));
  const example=draft.preview;const felt=el('div',undefined,'jack-community-preview');
  if(example){
    felt.append(el('strong','Example deal — not an actual live match'));
    felt.append(box('div',example.counts.slice(1).map((n,i)=>box('div',[el('small','Seat '+(i+2)+' · '+n+' cards'),face('?')],'jack-community-example-seat')),'jack-community-example-row'));
    const center=box('div',example.discard?[face('?'),el('span','Stock · '+example.stock),face(example.discard),el('span','Discard')]:[el('span',example.phase==='trump'?'Choose trump first':'Played tricks appear here')],'jack-community-example-row');
    felt.append(center,el('small','Your sample hand'),box('div',example.hand.map(face),'jack-community-example-row'));
  }else felt.append(el('span','A felt table with player hands and legal card actions.'));
  preview.append(felt);
  preview.append(b('Confirm & publish',async()=>{if(busy||!confirm('Publish this exact design to the community catalog under your username?'))return;busy=true;setBusy(true);try{await req('/publish',{id:draft.id,revision:draft.revision});if(alive()){draft=null;busy=false;await browse()}}catch(e){if(alive())status.textContent=e.message}finally{busy=false;if(alive())setBusy(false)}},'jack-mode'),b('Discard draft',async()=>{if(busy||!confirm('Delete this private draft?'))return;busy=true;setBusy(true);try{await req('/discard',{id:draft.id,revision:draft.revision});if(alive()){busy=false;await create()}}catch(e){if(alive())status.textContent=e.message}finally{busy=false;if(alive())setBusy(false)}}));content.append(preview);
 }
 function setBusy(value){for(const x of page.querySelectorAll('button,input,select,textarea'))x.disabled=value}
}
window.JACK_COMMUNITY={render};
})();
