"use strict";
const $=i=>document.getElementById(i),el=(t,c,x)=>{const n=document.createElement(t);if(c)n.className=c;if(x!==undefined)n.textContent=x;return n;},ap=(n,b)=>n&&n.setAttribute("aria-pressed",b?"true":"false"),ae=(n,t,f)=>n&&n.addEventListener(t,f),cl=(n,k,b)=>n&&n.classList.toggle(k,b);
const lv=$("m-login-view"),av=$("m-app-view"),lf=$("m-login-form"),si=$("m-secret-input"),pi=$("m-pair-input"),pBtn=$("m-pair-btn"),le=$("m-login-error"),cb=$("m-conn-badge"),ct=$("m-conn-text"),sp=$("m-stage-pill"),vb=$("m-voice-badge"),mdP=$("m-mode-pill"),ar=$("m-accent-row"),tk=$("m-takeover-btn"),sb=$("m-stop-btn"),tb=$("m-theme-btn"),pb=$("m-priv-btn"),ee=$("m-exec-modes"),ht=$("m-hazard-tray"),sc=$("m-steps-card"),sl=$("m-steps-list"),pp=$("m-plan-pill"),se=$("m-stream"),ce=$("m-chips"),df=$("m-dock"),mi=$("m-input"),mb=$("m-mic-btn"),lb=$("m-live-btn"),mBtn=$("m-more-btn"),mp=$("m-more-panel"),rEl=document.documentElement;
let ws,lws,rc,tid,rec,tt,busy=false,live=false,muted=false,moreOpen=false,uCtrl=false,th={accent:"teal",appearance:"dark",reduce_transparency:false};
const mm=new Map(),hm=new Map(),stps=[],META={teal:"#0A1A1E",rust:"#1C100C",obsidian:"#0F1115",cobalt:"#0B1426",sage:"#0C1A14"},ML={background:"Quiet",guide:"Guide",dry_run:"Preview",drive:"Take over"};
const pref=(k,v)=>{try{if(v===undefined)return localStorage.getItem(k);localStorage.setItem(k,String(v));}catch{}return null;};
const api=(u,b,f)=>fetch(u,{method:"POST",headers:{"Content-Type":"application/json","X-Sushi-Client":"mobile"},body:JSON.stringify(b)}).then(r=>f?f(r):null).catch(()=>{});
const getJ=(u,f)=>fetch(u).then(r=>r.ok?r.json():null).then(d=>d&&f(d)).catch(()=>{});
const sync=()=>{const h=se.children.length>0||!ht.classList.contains("hidden")||!sc.classList.contains("hidden");cl(av,"is-compact",!h&&!moreOpen);cl(se,"hidden",!se.children.length);};
function setUi(p={},ps=false){
const a=String(p.accent||th.accent).toLowerCase(),acc=META[a]?a:th.accent,app=p.appearance==="light"||p.appearance==="dark"?p.appearance:(p.theme==="light"||p.theme==="dark"?p.theme:th.appearance);
th={accent:acc,appearance:app,reduce_transparency:typeof p.reduce_transparency==="boolean"?p.reduce_transparency:th.reduce_transparency};
rEl.setAttribute("data-accent",acc);rEl.setAttribute("data-theme",app);rEl.setAttribute("data-reduce-transparency",th.reduce_transparency?"true":"false");
pref("sushi_accent",acc);pref("sushi_theme",app);
const m=document.querySelector('meta[name="theme-color"]');if(m)m.setAttribute("content",app==="light"?"#F4FBFA":META[acc]);
if(tb){tb.textContent=app==="light"?"Light":"Dark";ap(tb,app==="light");}
if(ar)ar.querySelectorAll("[data-m-accent]").forEach(b=>{const s=b.getAttribute("data-m-accent")===acc;cl(b,"sel",s);ap(b,s);});
if(ps)api("/api/ui/theme",th);}
setUi({accent:pref("sushi_accent")||"teal",appearance:pref("sushi_theme")||"dark"});
ae(tb,"click",()=>setUi({appearance:th.appearance==="light"?"dark":"light"},true));
ae(mBtn,"click",()=>{moreOpen=!moreOpen;cl(mp,"hidden",!moreOpen);ap(mBtn,moreOpen);mBtn.setAttribute("aria-expanded",moreOpen?"true":"false");sync();});
ae(ar,"click",e=>{const b=e.target.closest("[data-m-accent]");if(b)setUi({accent:b.getAttribute("data-m-accent")},true);});
const setConn=s=>{cb.className="mp "+s;ct.textContent=s==="online"?"Connected":"Offline";};
const setCtrl=v=>{uCtrl=Boolean(v);tk.textContent=uCtrl?"Resume":"Take over";ap(tk,uCtrl);cl(tk,"act",uCtrl);};
function setStage(st,id){
const s=String(st||"IDLE").toUpperCase();busy=/^(ROUTING|THINKING|ACTING|VERIFYING)$/.test(s);
tid=busy&&id?String(id):(/^(DONE|ERROR|IDLE)$/.test(s)?null:tid);
sp.textContent=uCtrl?"Paused":({ROUTING:"Routing",THINKING:"Thinking",ACTING:"Working",VERIFYING:"Checking",ERROR:"Stopped"})[s]||"Ready";
cl(sb,"act",busy);}
function pushStep(stage,label){
const x=String(label||"").trim();if(!x)return;
stps.push({s:String(stage||"INFO").toUpperCase(),l:x.slice(0,90)});if(stps.length>6)stps.shift();
sl.replaceChildren();stps.slice(-5).forEach(o=>{const li=el("li","si");li.append(el("span","ss",o.s),el("span","",o.l));sl.appendChild(li);});
sc.classList.remove("hidden");sync();}
const syncV=()=>{const m=live?"Live Voice":(rec&&rec.state==="recording"?"One-Shot":"Voice");vb.textContent=muted?m+" · Muted":m;};
function syncEx(s){
if(!s||typeof s!=="object")return;if(s.ui_theme)setUi(s.ui_theme);
const md=String(s.execution_mode||"").toLowerCase();
if(ee&&md){ee.querySelectorAll("[data-exec-mode]").forEach(b=>{const a=b.getAttribute("data-exec-mode")===md;cl(b,"act",a);ap(b,a);});if(mdP)mdP.textContent=ML[md]||"Quiet";}
if(pb&&typeof s.private_mode==="boolean"){cl(pb,"act",s.private_mode);ap(pb,s.private_mode);pb.textContent=s.private_mode?"Private On":"Private";}
if(typeof s.user_control_active==="boolean"){setCtrl(s.user_control_active);setStage(busy?"ACTING":"IDLE",tid);}}
function addMsg(role,text,mid){
if(mid&&mm.has(mid)){const m=mm.get(mid);m.bd.textContent=text;se.scrollTop=se.scrollHeight;return m;}
const c=el("article","mg2 "+(role==="user"?"iu":"ia")),h=el("div","mh2"),ts=el("div","hidden"),bd=el("div","mb2",text||"");
h.append(el("span","",role==="user"?"You":"Sushi"),el("span","",new Date().toLocaleTimeString([],{hour:"2-digit",minute:"2-digit"})));
c.append(h,ts,bd);se.appendChild(c);se.scrollTop=se.scrollHeight;sync();
const e={ts,bd,tr:null};if(mid)mm.set(mid,e);return e;}
function addTr(id,ln){
const m=mm.get(id)||addMsg("assistant","",id);
if(!m.tr){m.ts.classList.remove("hidden");const box=el("div","tr col"),hd=el("div","th"),sm=el("span","","Working…"),tg=el("button","m-btn","Expand"),log=el("div","tl");
tg.type="button";ae(tg,"click",()=>{tg.textContent=box.classList.toggle("col")?"Expand":"Collapse";});hd.append(sm,tg);box.append(hd,log);m.ts.appendChild(box);m.tr={sm,log};}
m.tr.log.appendChild(el("div","",ln));}
function tick(){const n=Date.now();hm.forEach(e=>{const l=Math.max(0,Math.ceil((e.exp-n)/1000));e.ttl.textContent=l?l+"s left":"Expired";if(!l)e.dn.disabled=true;});if(!hm.size&&tt){clearInterval(tt);tt=null;}}
function rmHz(id){const e=hm.get(String(id||""));if(e){e.c.remove();hm.delete(String(id||""));}cl(ht,"hidden",!hm.size);sync();}
function mkHz(ev){
const id=String(ev.request_id||ev.approval_id||"");if(!id||hm.has(id))return;ht.classList.remove("hidden");sync();
const c=el("div","hc"),hd=el("div","hh"),s=Number(ev.expires_in_s||120),ttl=el("span","hl",s+"s left"),h=String(ev.sha256||ev.canonical_hash||ev.action_hash||"").slice(0,12),dn=el("button","m-btn m-btn-stop","Deny safely");
dn.type="button";ae(dn,"click",()=>{dn.disabled=true;api("/api/approvals/"+encodeURIComponent(id),{decision:"deny"},()=>rmHz(id));});
hd.append(el("div","ht","Red approval on PC"),ttl);
c.append(hd,el("div","",String(ev.summary||ev.action||"Sensitive action")),el("div","hm","ID "+id+(h?" · "+h:"")),el("div","hn","Confirm on PC or deny here."),dn);
hm.set(id,{c,ttl,dn,exp:Date.now()+s*1000});ht.appendChild(c);if(!tt)tt=setInterval(tick,1000);}
const hydrate=()=>getJ("/api/mobile/live-state",d=>{
if(d.presence){muted=!!d.presence.tts_muted;live=!!d.presence.live_voice_active;syncV();syncEx(d.presence);}
if(Array.isArray(d.steps))d.steps.slice(-5).forEach(s=>pushStep(s.stage,s.label));
if(Array.isArray(d.approvals))d.approvals.forEach(mkHz);
cl(pp,"hidden",!(Array.isArray(d.pending_plans)&&d.pending_plans.length));});
function onEv(ev){
if(!ev||!ev.type)return;const id=ev.turn_id||ev.message_id||null,t=ev.type;
if(t==="ui_theme_changed")setUi(ev);
else if(t==="user_message"&&ev.text)addMsg("user",ev.text);
else if(t==="turn_stage"){setStage(ev.stage,id);if(ev.label){pushStep(ev.stage,ev.label);if(id)addTr(id,ev.label);}}
else if(t==="orchestra_stage_changed")pushStep(ev.stage||"ORCH","Orchestra: "+ev.stage);
else if(t==="thinking_delta"&&ev.delta)addTr(id||"live",ev.delta);
else if(t==="assistant_chunk"){const m=mm.get(id)||addMsg("assistant","",id);addMsg("assistant",(m.bd.textContent||"")+(ev.delta||""),id);}
else if(t==="assistant_done"){setStage("DONE",id);if(ev.full_text)addMsg("assistant",ev.full_text,id);const m=mm.get(id);if(m&&m.tr)m.tr.sm.textContent="Done";}
else if(t==="approval_request"||t==="gui_confirmation_required")mkHz(ev);
else if(t==="approval_resolved")rmHz(ev.request_id);
else if(t==="plan_created"){cl(pp,"hidden",false);cl(sc,"hidden",false);sync();}
else if(t==="plan_confirmed"||t==="plan_cancelled")cl(pp,"hidden",true);
else if(t==="user_control_changed"){setCtrl(ev.state==="USER_CONTROL");setStage(uCtrl?"IDLE":"ACTING",id);}
else if(t==="presence_state")syncEx(ev);
else if(t==="emergency_stop"){setCtrl(true);setStage("IDLE",null);pushStep("STOP","Stopped");addMsg("assistant","Stopped all actions.","stop-"+Date.now());}
else if(t==="error"){setStage("ERROR",id);addMsg("assistant","Error: "+(ev.message||"Failed"));}}
function connWs(){
if(ws&&ws.readyState<2)return;
ws=new WebSocket((location.protocol==="https:"?"wss:":"ws:")+"//"+location.host+"/ws?client=mobile");
ae(ws,"open",()=>{setConn("online");if(rc){clearTimeout(rc);rc=null;}hydrate();});
ae(ws,"message",e=>{try{onEv(JSON.parse(e.data));}catch{}});
ae(ws,"close",()=>{setConn("offline");if(!rc)rc=setTimeout(connWs,3000);});}
async function sendChat(text,sid){
const q=(text||"").trim();if(!q)return;addMsg("user",q);setStage("THINKING",null);
const res=await fetch("/api/chat",{method:"POST",headers:{"Content-Type":"application/json","X-Sushi-Client":"mobile"},body:JSON.stringify({text:q,session_id:sid||"mobile",profile:"fast"})});
if(!res.ok){addMsg("assistant","Server unavailable.");setStage("ERROR",null);return;}
const dec=new TextDecoder(),rd=res.body.getReader();let buf="",full="",cur="sse-"+Date.now();
while(true){const{done,value}=await rd.read();if(done)break;buf+=dec.decode(value,{stream:true});const blks=buf.split(/\r?\n\r?\n/);buf=blks.pop()||"";
for(const blk of blks){let evN="message",ds="";for(const ln of blk.split(/\r?\n/)){if(ln.startsWith("event:"))evN=ln.slice(6).trim();else if(ln.startsWith("data:"))ds+=ln.slice(5).trim();}
if(!ds)continue;let d;try{d=JSON.parse(ds);}catch{continue;}
if(evN==="chunk"&&d.delta){full+=d.delta;addMsg("assistant",full,cur);}else if(evN==="done"){setStage("DONE",cur);if(d.full_text)addMsg("assistant",d.full_text,cur);}else if(evN==="turn_stage"||evN==="thinking_delta")onEv({type:evN,...d});}}}
const postP=(a,t)=>api("/api/presence/action",t?{action:a,text:t}:{action:a},r=>r.ok?r.json().then(syncEx):null);
ae(sb,"click",async()=>{if(tid)await fetch("/api/turns/"+encodeURIComponent(tid)+"/abort",{method:"POST"}).catch(()=>{});await fetch("/api/emergency-stop",{method:"POST"}).catch(()=>{});setStage("IDLE",null);});
ae(tk,"click",()=>postP(uCtrl?"resume":"emergency_stop"));
ae(pb,"click",()=>postP("toggle_private_mode"));
ae(ee,"click",e=>{const b=e.target.closest("[data-exec-mode]");if(b)postP("set_execution_mode",b.getAttribute("data-exec-mode"));});
ae(df,"submit",e=>{e.preventDefault();const v=mi.value;mi.value="";sendChat(v);});
ae(ce,"click",e=>{const b=e.target.closest("[data-chip]");if(!b)return;const c=b.getAttribute("data-chip");if(c==="Resume")postP("resume");else sendChat(c);});
ae(mb,"click",async()=>{
if(rec&&rec.state==="recording"){rec.stop();return;}
if(!navigator.mediaDevices?.getUserMedia){addMsg("assistant","Mic unavailable.");return;}
const st=await navigator.mediaDevices.getUserMedia({audio:true}),ck=[];rec=new MediaRecorder(st);
ae(rec,"dataavailable",e=>e.data.size>0&&ck.push(e.data));
ae(rec,"stop",async()=>{st.getTracks().forEach(t=>t.stop());mb.textContent="Mic";ap(mb,false);syncV();
const form=new FormData();form.append("file",new Blob(ck,{type:"audio/webm"}),"voice.webm");setStage("THINKING",null);
const r=await fetch("/api/voice",{method:"POST",body:form});
if(r.ok){const d=await r.json(),tx=String(d.text||d.transcript||"").trim();if(d.reply){if(tx)addMsg("user",tx);addMsg("assistant",d.reply);setStage("DONE",null);}else if(tx)sendChat(tx);else setStage("IDLE",null);}else setStage("ERROR",null);});
rec.start();mb.textContent="Stop";ap(mb,true);syncV();});
ae(lb,"click",()=>{
if(lws&&lws.readyState===1){lws.send(JSON.stringify({type:"live_voice_control",action:"stop"}));lws.close();return;}
lws=new WebSocket((location.protocol==="https:"?"wss:":"ws:")+"//"+location.host+"/ws/live-voice");
ae(lws,"open",()=>{live=true;ap(lb,true);lb.textContent="Live On";syncV();lws.send(JSON.stringify({type:"live_voice_control",action:"start"}));});
ae(lws,"message",e=>{try{const d=JSON.parse(e.data);if(d.type==="live_voice_transcript"&&d.text)addMsg(d.role==="user"?"user":"assistant",d.text);}catch{}});
ae(lws,"close",()=>{live=false;ap(lb,false);lb.textContent="Live";syncV();});});
const enter=()=>{lv.classList.add("hidden");av.classList.remove("hidden");connWs();getJ("/api/ui/theme",t=>setUi(t));hydrate();};
async function claimPairCode(rawCode){const code=String(rawCode||"").trim();if(!/^\d{6}$/.test(code)){le.textContent="Enter the 6-digit pairing code from your laptop.";le.classList.remove("hidden");return false;}le.classList.add("hidden");try{const r=await fetch("/api/presence/pair/claim",{method:"POST",headers:{"Content-Type":"application/json","X-Sushi-Client":"mobile"},body:JSON.stringify({code})});if(!r.ok){const d=await r.json().catch(()=>({}));le.textContent=d.detail||"Pairing code expired or invalid — refresh the QR on your laptop.";le.classList.remove("hidden");return false;}if(history.replaceState)history.replaceState(null,"","/m");enter();return true;}catch{le.textContent="Couldn't reach your laptop. Check that Tailscale is on.";le.classList.remove("hidden");return false;}}
ae(pBtn,"click",()=>{claimPairCode(pi?pi.value:"");});
ae(lf,"submit",async e=>{e.preventDefault();le.classList.add("hidden");const r=await fetch("/api/auth/login",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({secret:si.value})});if(!r.ok){le.textContent="Invalid access code";le.classList.remove("hidden");return;}enter();});
(async()=>{const qsCode=new URLSearchParams(location.search).get("code");try{const r=await fetch("/api/auth/me");if(r.ok){if(qsCode&&history.replaceState)history.replaceState(null,"","/m");enter();return;}}catch{}lv.classList.remove("hidden");if(qsCode&&/^\d{6}$/.test(qsCode)){if(pi)pi.value=qsCode;claimPairCode(qsCode);}})();