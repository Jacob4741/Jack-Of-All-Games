/* One playback controller for feedback, log and automatic narration. */
(()=>{'use strict';
const $=id=>document.getElementById(id);let generation=0,controller=null,playing=null,objectURL=null,phase='idle',target=null,utterance=null,lastMessage='',provider='ElevenLabs';
const prefs=()=>{try{return JSON.parse(localStorage.getItem('jackSettings')||'{}')}catch{return {}}};
function button(t,fn){const e=document.createElement('button');e.type='button';e.className='secondary small';e.textContent=t;e.onclick=fn;return e}
const controls={};
function attachControls(name,play,read){
  const wrap=document.createElement('span');
  wrap.className='jack-voice-controls';
  play.after(wrap);
  const pause=button('Pause',()=>pausePlayback(name));
  const stop=button('Stop',stopPlayback);
  const status=document.createElement('small');
  status.setAttribute('aria-live','polite');
  wrap.append(play,pause,stop,status);
  controls[name]={play,pause,stop,status};
  play.onclick=read;
  update();
}
for(const [name,id] of [['report','listenReport'],['log','listenEvent']]){
  const play=$(id);
  if(play)attachControls(name,play,()=>{
    if(name==='report'&&reportData)start(name,reportData.text,{});
    if(name==='log'){
      const events=state?.game?.events||[];
      if(events.length)start(name,events.map(e=>e.text).join('\n'),{log:true,event:events[0].seq,end_event:events.at(-1).seq});
    }
  });
}
window.jackReplyAudio=(play,id,text)=>attachControls('reply-'+id,play,
  ()=>start('reply-'+id,text,{reply_id:id}));
function update(message=lastMessage){lastMessage=message;for(const [name,c] of Object.entries(controls)){const selected=target===name;c.play.disabled=selected&&phase!=='idle';c.pause.disabled=!selected||!['playing','paused'].includes(phase);c.pause.textContent=selected&&phase==='paused'?'Resume':'Pause';c.stop.disabled=!selected||phase==='idle';c.status.textContent=selected?message:''}}
function release(){if(utterance){utterance.onend=null;utterance.onerror=null;utterance=null;window.speechSynthesis?.cancel()}if(playing){playing.pause();playing.onended=null;playing.onerror=null;playing.removeAttribute('src');playing=null;audio=null}if(objectURL){URL.revokeObjectURL(objectURL);objectURL=null}}
function stopPlayback(){generation++;controller?.abort();controller=null;release();phase='idle';target=null;update('')}
window.jackClearReplyAudio=()=>{if(target?.startsWith('reply-'))stopPlayback();for(const k of Object.keys(controls))if(k.startsWith('reply-'))delete controls[k];update()};
function pausePlayback(name){if(target!==name)return;if(phase==='playing'){playing?.pause();if(utterance)window.speechSynthesis?.pause();phase='paused';update('Paused · '+provider)}else if(phase==='paused'){if(playing)playing.play().catch(()=>failed(name,'Playback blocked. Press Listen again.'));if(utterance)window.speechSynthesis?.resume();phase='playing';update('Playing · '+provider)}}
function failed(name,message){
  stopPlayback();
  if(controls[name])controls[name].status.textContent=message;
}
async function start(name,text,extra,offset=0){
  const p=prefs();
  if(p.muteAll||p.muteVoice||p.voiceVolume===0){
    if(controls[name])controls[name].status.textContent='Voice is muted in Settings.';
    return;
  }
  if((!session&&!extra.reply_id&&!extra.expansion)||!text.trim()||(target===name&&phase!=='idle'))return;
  stopPlayback();
  const id=generation;
  target=name;phase='loading';provider='ElevenLabs';update('Preparing ElevenLabs audio…');
  controller=new AbortController();
  function fallback(at,error){
    if(id!==generation)return;
    release();
    if(!window.speechSynthesis||!window.SpeechSynthesisUtterance){failed(name,error||'Audio unavailable.');return}
    // Browser narration is explicitly labeled; never send fallback text to a remote API.
    const rest=Array.from(text).slice(at).join('');
    if(!rest.trim()){stopPlayback();return}
    const parts=rest.match(/[\s\S]{1,220}(?:\s|$)|[\s\S]{1,220}/g)||[rest];
    provider='Device voice';
    function speak(i){
      if(id!==generation)return;
      if(i>=parts.length){stopPlayback();return}
      const u=new SpeechSynthesisUtterance(parts[i]);utterance=u;u.volume=(prefs().voiceVolume??90)/100;
      u.onend=()=>{if(id===generation){utterance=null;speak(i+1)}};
      u.onerror=()=>{if(id===generation)failed(name,'Device narration unavailable. Press Listen to retry.')};
      phase='playing';update('Playing · Device voice');
      try{window.speechSynthesis.speak(u)}catch{failed(name,'Device narration unavailable.')}
    }
    speak(0);
  }
  async function chunk(at){
    if(id!==generation)return;
    try{
      const path=extra.expansion?'/api/expansion/voice':extra.reply_id?'/api/ask-jack/voice':'/api/voice';
      const payload=extra.expansion?{...extra.expansion,offset:at}:extra.reply_id?extra:auth({...extra,offset:at});
      const res=await fetch(API+path,{method:'POST',credentials:'include',headers:{'Content-Type':'application/json'},
        body:JSON.stringify(payload),signal:controller.signal});
      if(!res.ok){
        const data=await res.json().catch(()=>({}));
        throw Error(data.detail||'ElevenLabs narration is unavailable.');
      }
      const next=Number(res.headers.get('X-Jack-Next-Offset')??-1);
      const blob=await res.blob();
      if(id!==generation)return;
      release();
      objectURL=URL.createObjectURL(blob);
      playing=new Audio(objectURL);
      audio=playing;
      playing.volume=(prefs().voiceVolume??90)/100;
      playing.onended=()=>{
        if(id!==generation)return;
        if(next>at){phase='loading';update('Loading next section…');chunk(next)}
        else stopPlayback();
      };
      playing.onerror=()=>{if(id===generation)fallback(at,'Could not play the ElevenLabs audio.')};
      await playing.play();
      if(id===generation&&playing){phase='playing';update('Playing · ElevenLabs')}
    }catch(error){
      if(id===generation&&error.name!=='AbortError'&&!utterance)fallback(at,error.message);
    }
  }
  if(window.JACK_CAPABILITIES?.elevenlabs===true)await chunk(offset);else fallback(offset,'Device narration unavailable.');
}
// Existing automatic narration calls use the same controller. Never interrupt a manual reading.
narrate=function(text,event){if(phase!=='idle')return;return start(event==null?'report':'log',text,event==null?{}:{event})};
// Click a log line to read from there; use the whole remaining log, in order.
$('events')?.addEventListener('click',e=>{const li=e.target.closest('li');if(!li)return;const events=state?.game?.events||[],i=[...$('events').children].indexOf(li);if(i<0||!events[i])return;stopPlayback();start('log',events.slice(i).map(x=>x.text).join('\n'),{log:true,event:events[i].seq,end_event:events.at(-1).seq})});
// Click a paragraph of feedback to read starting at that paragraph. Preserve formatting.
const report=$('reportText');function decorate(){if(!reportData||report.textContent!==reportData.text||report.querySelector('[data-read-offset]'))return;const text=reportData.text;report.replaceChildren();let offset=0;for(const piece of text.split(/(\n+)/)){if(!piece)continue;if(/^\n+$/.test(piece))report.append(document.createTextNode(piece));else{const span=document.createElement('span');span.textContent=piece;span.dataset.readOffset=String(offset);span.className='jack-read-part';span.tabIndex=0;span.setAttribute('role','button');span.title='Read from this paragraph';report.append(span)}offset+=Array.from(piece).length}}
if(report){new MutationObserver(decorate).observe(report,{childList:true,subtree:true,characterData:true});const read=e=>{const item=e.target.closest('[data-read-offset]');if(!item||!reportData)return;const at=Number(item.dataset.readOffset);stopPlayback();start('report',reportData.text,{},at)};report.addEventListener('click',read);report.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();read(e)}})}
function expansionRead(d,index=0,automatic=false){
  const events=d?.game?.events||[],last=d?.game?.event_total;
  if(!events.length||!Number.isInteger(last)||index<0||index>=events.length)return;
  if(automatic&&phase!=='idle')return;
  if(!automatic)stopPlayback();
  const first=last-events.length+1+index;
  start('expansion-log',events.slice(index).join('\n'),{expansion:{code:d.code,first,last}});
}
window.JACK_AUDIO={
  attachExpansion(play,getData){attachControls('expansion-log',play,()=>expansionRead(getData()))},
  readExpansion:expansionRead,
  stopExpansion(){if(target==='expansion-log')stopPlayback();delete controls['expansion-log']},
  stop:stopPlayback,
  sync(){const p=prefs();if(p.muteAll||p.muteVoice||p.voiceVolume===0)stopPlayback();else if(playing)playing.volume=(p.voiceVolume??90)/100},
};
$('leave')?.addEventListener('click',stopPlayback);window.addEventListener('pagehide',stopPlayback);document.addEventListener('change',()=>{const p=prefs();if(p.muteAll||p.muteVoice)stopPlayback()});update();
})();
