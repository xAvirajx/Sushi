"use strict";
const $=i=>document.getElementById(i),el=(t,c,x)=>{const n=document.createElement(t);if(c)n.className=c;if(x!==undefined)n.textContent=x;return n;},ap=(n,b)=>n.setAttribute("aria-pressed",b?"true":"false"),ae=(n,t,f)=>n&&n.addEventListener(t,f);
const lv=$("m-login-view"),av=$("m-app-view"),lf=$("m-login-form"),si=$("m-secret-input"),le=$("m-login-error"),cb=$("m-conn-badge"),ct=$("m-conn-text"),sp=$("m-stage-pill"),vb=$("m-voice-badge"),ar=$("m-accent-row"),sb=$("m-stop-btn"),tb=$("m-theme-btn"),pb=$("m-priv-btn"),ee=$("m-exec-modes"),ht=$("m-hazard-tray"),se=$("m-stream"),ce=$("m-chips"),df=$("m-dock"),mi=$("m-input"),mb=$("m-mic-btn"),lb=$("m-live-btn"),rEl=document.documentElement;
let ws=null,lws=null,rc=null,tid=null,busy=false,rec=null,live=false,muted=false;
const mm=new Map(),hm=new Map(),META={teal:"#0A1A1E",rust:"#1C100C",obsidian:"#0F1115",cobalt:"#0B1426",sage:"#0C1A14"};
let th={accent:"teal",appearance:"dark",reduce_transparency:false};
const pref=(k,v)=>{try{if(v===undefined)return localStorage.getItem(k);localStorage.setItem(k,String(v));}catch{}return null;};
const api=(u,b,f)=>fetch(u,{method:"POST",headers:{"Content-Type":"application/json","X-Sushi-Client":"mobile"},body:JSON.stringify(b)}).then(r=>f?f(r):null).catch(()=>{});
const getJ=(u,f)=>fetch(u).then(r=>r.ok?r.json():null).then(d=>{if(d)f(d);}).catch(()=>{});
function setUi(p={},ps=false){
  const a=String(p.accent||th.accent).toLowerCase(),acc=META[a]?a:th.accent;
  const app=p.appearance==="light"||p.appearance==="dark"?p.appearance:(p.theme==="light"||p.theme==="dark"?p.theme:th.appearance);
  th={accent:acc,appearance:app,reduce_transparency:typeof p.reduce_transparency==="boolean"?p.reduce_transparency:th.reduce_transparency};
  rEl.setAttribute("data-accent",acc);rEl.setAttribute("data-theme",app);rEl.setAttribute("data-reduce-transparency",th.reduce_transparency?"true":"false");
  pref("sushi_accent",acc);pref("sushi_theme",app);
  const m=document.querySelector('meta[name="theme-color"]');if(m)m.setAttribute("content",app==="light"?"#F4FBFA":META[acc]);
  if(tb){tb.textContent=app==="light"?"Light":"Dark";ap(tb,app==="light");}
  if(ar)ar.querySelectorAll("[data-m-accent]").forEach(b=>{const s=b.getAttribute("data-m-accent")===acc;b.classList.toggle("is-selected",s);ap(b,s);});
  if(ps)api("/api/ui/theme",th);
}
setUi({accent:pref("sushi_accent")||"teal",appearance:pref("sushi_theme")||"dark"},false);
ae(tb,"click",()=>setUi({appearance:th.appearance==="light"?"dark":"light"},true));
ae(ar,"click",e=>{const b=e.target.closest("[data-m-accent]");if(b)setUi({accent:b.getAttribute("data-m-accent")},true);});
const setConn=s=>{cb.className="m-pill "+s;ct.textContent=s==="online"?"Connected":"Offline";};
function setStage(st,id){
  const s=String(st||"IDLE").toUpperCase();
  busy=s==="ROUTING"||s==="THINKING"||s==="ACTING"||s==="VERIFYING";
  tid=busy&&id?String(id):(s==="DONE"||s==="ERROR"||s==="IDLE"?null:tid);
  sp.textContent=({ROUTING:"Routing",THINKING:"Thinking",ACTING:"Working",VERIFYING:"Checking",ERROR:"Stopped"})[s]||"Ready";
  sb.classList.toggle("is-active",busy);
}
const syncV=()=>{const m=live?"Live Voice":(rec&&rec.state==="recording"?"One-Shot":"Voice");vb.textContent=muted?m+" · Muted":m;};
function syncEx(s){
  if(!s||typeof s!=="object")return;
  if(s.ui_theme)setUi(s.ui_theme,false);
  const md=String(s.execution_mode||"").toLowerCase();
  if(ee&&md)ee.querySelectorAll("[data-exec-mode]").forEach(b=>{const a=b.getAttribute("data-exec-mode")===md;b.classList.toggle("is-active",a);ap(b,a);});
  if(pb&&typeof s.private_mode==="boolean"){pb.classList.toggle("is-active",s.private_mode);ap(pb,s.private_mode);pb.textContent=s.private_mode?"Private On":"Private";}
}
function addMsg(role,text,mid){
  if(mid&&mm.has(mid)){const m=mm.get(mid);m.body.textContent=text;se.scrollTop=se.scrollHeight;return m;}
  const c=el("article","m-msg "+(role==="user"?"is-user":"is-assistant")),h=el("div","m-msg-head"),ts=el("div","m-trace-slot hidden"),bd=el("div","m-msg-body",text||"");
  h.append(el("span","",role==="user"?"You":"Sushi"),el("span","",new Date().toLocaleTimeString([],{hour:"2-digit",minute:"2-digit"})));
  c.append(h,ts,bd);se.appendChild(c);se.scrollTop=se.scrollHeight;
  const e={card:c,traceSlot:ts,body:bd,trace:null};if(mid)mm.set(mid,e);return e;
}
function addTr(id,ln){
  const m=mm.get(id)||addMsg("assistant","",id);
  if(!m.trace){
    m.traceSlot.classList.remove("hidden");
    const box=el("div","m-trace is-collapsed"),hd=el("div","m-trace-head"),sm=el("span","m-trace-summary","Working…"),tg=el("button","m-btn m-trace-toggle","Expand"),log=el("div","m-trace-log");
    tg.type="button";ae(tg,"click",()=>{tg.textContent=box.classList.toggle("is-collapsed")?"Expand":"Collapse";});
    hd.append(sm,tg);box.append(hd,log);m.traceSlot.appendChild(box);m.trace={box,summary:sm,log};
  }
  m.trace.log.querySelectorAll(".m-trace-line").forEach(n=>n.classList.add("is-past"));
  m.trace.log.appendChild(el("div","m-trace-line",ln));
}
function rmHz(id){const c=hm.get(String(id||""));if(c){c.remove();hm.delete(String(id||""));}if(!hm.size)ht.classList.add("hidden");}
function mkHz(ev){
  const id=String(ev.request_id||ev.approval_id||"");if(!id||hm.has(id))return;
  ht.classList.remove("hidden");
  const c=el("div","m-hazard-card"),h=String(ev.sha256||ev.canonical_hash||ev.action_hash||"").slice(0,12),dn=el("button","m-btn m-btn-stop","Deny action");
  dn.type="button";ae(dn,"click",()=>{dn.disabled=true;api("/api/approvals/"+encodeURIComponent(id),{decision:"deny"},()=>rmHz(id));});
  c.append(el("div","m-hazard-title","Approval required on laptop"),el("div","",String(ev.summary||ev.action||"Sensitive action paused")),el("div","m-hazard-meta","ID "+id+(h?" · "+h:"")),el("div","m-hazard-note","Confirm on laptop or deny safely here."),dn);
  hm.set(id,c);ht.appendChild(c);
}
function onEv(ev){
  if(!ev||!ev.type)return;
  const id=ev.turn_id||ev.message_id||null,t=ev.type;
  if(t==="ui_theme_changed")setUi(ev,false);
  else if(t==="user_message"&&ev.text)addMsg("user",ev.text);
  else if(t==="turn_stage"){setStage(ev.stage,id);if(id&&ev.label)addTr(id,ev.label);}
  else if(t==="thinking_delta"&&ev.delta)addTr(id||"live",ev.delta);
  else if(t==="assistant_chunk"){const m=mm.get(id)||addMsg("assistant","",id);addMsg("assistant",(m.body.textContent||"")+(ev.delta||""),id);}
  else if(t==="assistant_done"){setStage("DONE",id);if(ev.full_text)addMsg("assistant",ev.full_text,id);const m=mm.get(id);if(m&&m.trace)m.trace.summary.textContent="Completed";}
  else if(t==="approval_request"||t==="gui_confirmation_required")mkHz(ev);
  else if(t==="approval_resolved")rmHz(ev.request_id);
  else if(t==="presence_state")syncEx(ev);
  else if(t==="emergency_stop"){setStage("IDLE",null);addMsg("assistant","Stopped all actions.","stop-"+Date.now());}
  else if(t==="error"){setStage("ERROR",id);addMsg("assistant","Error: "+(ev.message||"Request failed"));}
}
function connWs(){
  if(ws&&(ws.readyState===0||ws.readyState===1))return;
  ws=new WebSocket((location.protocol==="https:"?"wss:":"ws:")+"//"+location.host+"/ws");
  ae(ws,"open",()=>{setConn("online");if(rc){clearTimeout(rc);rc=null;}});
  ae(ws,"message",e=>{try{onEv(JSON.parse(e.data));}catch{}});
  ae(ws,"close",()=>{setConn("offline");if(!rc)rc=setTimeout(connWs,3000);});
}
async function sendChat(text,sid){
  const q=(text||"").trim();if(!q)return;
  addMsg("user",q);setStage("THINKING",null);
  const res=await fetch("/api/chat",{method:"POST",headers:{"Content-Type":"application/json","X-Sushi-Client":"mobile"},body:JSON.stringify({text:q,session_id:sid||"mobile",profile:"fast"})});
  if(!res.ok){addMsg("assistant","Unable to reach server.");setStage("ERROR",null);return;}
  const dec=new TextDecoder(),rd=res.body.getReader();let buf="",full="",cur="sse-"+Date.now();
  while(true){
    const{done,value}=await rd.read();if(done)break;
    buf+=dec.decode(value,{stream:true});const blks=buf.split(/\r?\n\r?\n/);buf=blks.pop()||"";
    for(const blk of blks){
      let evN="message",ds="";
      for(const ln of blk.split(/\r?\n/)){if(ln.startsWith("event:"))evN=ln.slice(6).trim();else if(ln.startsWith("data:"))ds+=ln.slice(5).trim();}
      if(!ds)continue;
      let d;try{d=JSON.parse(ds);}catch{continue;}
      if(evN==="chunk"&&d.delta){full+=d.delta;addMsg("assistant",full,cur);}
      else if(evN==="done"){setStage("DONE",cur);if(d.full_text)addMsg("assistant",d.full_text,cur);}
      else if(evN==="turn_stage")onEv({type:"turn_stage",...d});
      else if(evN==="thinking_delta")onEv({type:"thinking_delta",...d});
    }
  }
}
const postP=(a,t)=>api("/api/presence/action",t?{action:a,text:t}:{action:a},r=>r.ok?r.json().then(syncEx):null);
ae(sb,"click",async()=>{if(tid)await fetch("/api/turns/"+encodeURIComponent(tid)+"/abort",{method:"POST"}).catch(()=>{});await fetch("/api/emergency-stop",{method:"POST"}).catch(()=>{});setStage("IDLE",null);});
ae(pb,"click",()=>postP("toggle_private_mode"));
ae(ee,"click",e=>{const b=e.target.closest("[data-exec-mode]");if(b)postP("set_execution_mode",b.getAttribute("data-exec-mode"));});
ae(df,"submit",e=>{e.preventDefault();const v=mi.value;mi.value="";sendChat(v);});
ae(ce,"click",e=>{const b=e.target.closest("[data-chip]");if(!b)return;const c=b.getAttribute("data-chip");if(c==="Resume")postP("resume");else sendChat(c);});
ae(mb,"click",async()=>{
  if(rec&&rec.state==="recording"){rec.stop();return;}
  if(!navigator.mediaDevices||!navigator.mediaDevices.getUserMedia){addMsg("assistant","Microphone unavailable over this connection.");return;}
  const st=await navigator.mediaDevices.getUserMedia({audio:true}),ck=[];rec=new MediaRecorder(st);
  ae(rec,"dataavailable",ev=>{if(ev.data.size>0)ck.push(ev.data);});
  ae(rec,"stop",async()=>{
    st.getTracks().forEach(t=>t.stop());mb.textContent="Mic";ap(mb,false);syncV();
    const form=new FormData();form.append("file",new Blob(ck,{type:"audio/webm"}),"voice.webm");
    setStage("THINKING",null);const res=await fetch("/api/voice",{method:"POST",body:form});
    if(res.ok){const d=await res.json();if(d.transcript)addMsg("user",d.transcript);if(d.reply)addMsg("assistant",d.reply);setStage("DONE",null);}else setStage("ERROR",null);
  });
  rec.start();mb.textContent="Stop";ap(mb,true);syncV();
});
ae(lb,"click",()=>{
  if(lws&&lws.readyState===1){lws.send(JSON.stringify({type:"live_voice_control",action:"stop"}));lws.close();return;}
  lws=new WebSocket((location.protocol==="https:"?"wss:":"ws:")+"//"+location.host+"/ws/live-voice");
  ae(lws,"open",()=>{live=true;ap(lb,true);lb.textContent="Live On";syncV();lws.send(JSON.stringify({type:"live_voice_control",action:"start"}));});
  ae(lws,"message",e=>{try{const d=JSON.parse(e.data);if(d.type==="live_voice_transcript"&&d.text)addMsg(d.role==="user"?"user":"assistant",d.text);}catch{}});
  ae(lws,"close",()=>{live=false;ap(lb,false);lb.textContent="Live";syncV();});
});
function enterApp(){
  lv.classList.add("hidden");av.classList.remove("hidden");connWs();
  getJ("/api/ui/theme",t=>setUi(t,false));
  getJ("/api/presence/status",s=>{muted=Boolean(s.tts_muted);live=Boolean(s.live_voice_active);syncV();syncEx(s);});
}
ae(lf,"submit",async e=>{
  e.preventDefault();le.classList.add("hidden");
  const res=await fetch("/api/auth/login",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({secret:si.value})});
  if(!res.ok){le.textContent="Invalid secret";le.classList.remove("hidden");return;}
  enterApp();
});
(async()=>{try{const r=await fetch("/api/auth/me");if(r.ok)enterApp();else lv.classList.remove("hidden");}catch{lv.classList.remove("hidden");}})();
