"use strict";
(() => {
  const m=JSON.parse(document.getElementById("governor-model").textContent);
  const $=id=>document.getElementById(id);
  const make=(tag,cls,text)=>{
    const e=document.createElement(tag);
    if(cls)e.className=cls;
    if(text!==undefined&&text!==null)e.textContent=String(text);
    return e;
  };
  const button=(text,cls="outline")=>{const b=make("button",cls,text);b.type="button";return b;};
  const states={pending:"Pending",reserved:"Reserved",running:"Running",blocked:"Blocked",completed:"Complete",released:"Released"};
  const reasons={
    queued:"Waiting in recorded queue",capacity_exceeded:"Requested memory exceeds budget",
    capacity_wait:"Waiting for memory budget",slot_wait:"Waiting for a slot",startup_wait:"Waiting for startup capacity",
    fairness_wait:"Waiting for fairness window",fixture_reserved:"Fixture reservation recorded",
    fixture_running:"Fixture acknowledged as running",fixture_completed:"Fixture marked completed",fixture_released:"Fixture reservation released",
    reconciliation_required:"Reconciliation required",unknown:"Unrecognized reason (unknown)"
  };
  const hints={
    pending:"No fixture slot or memory reservation has been recorded. Priority below only arranges the displayed queue.",
    reserved:"Only fixture budget has been reserved. No real process startup, PID or execution has been observed.",
    running:"Core fixture recorded a running acknowledgment. No actual process or OS measurement is attached.",
    completed:"Historical fixture acknowledgment; not proof of real work.",
    released:"Historical reservation was released by the fixture; not a process termination receipt.",
    blocked:"The fixture is blocked. This preview cannot clear it or issue an approval."
  };
  const sessions=m.sessions,hosts=m.hosts;
  const hostById=new Map(hosts.map(h=>[h.host_id,h]));
  const active=new Set(["reserved","running"]),terminal=new Set(["completed","released"]);
  const nameState=s=>states[s]||"Unknown";
  const describe=s=>reasons[s.reason]||"No reason recorded";
  const statePill=s=>make("span","status "+s,nameState(s));
  function memory(mib){
    if(mib===null||mib===undefined)return "Unknown";
    if(mib<1024)return mib+" MiB";
    return Number((mib/1024).toFixed(2))+" GiB";
  }
  const counts=Object.fromEntries(Object.keys(states).map(s=>[s,sessions.filter(t=>t.state===s).length]));
  const pending=counts.pending,allocated=counts.reserved+counts.running,ended=counts.completed+counts.released;
  const pendingRows=sessions.filter(t=>t.state==="pending");
  const priorityMap=new Map();
  const effective=t=>priorityMap.get(t.request_id)||t.priority;
  const comparePending=(a,b)=>((effective(a)==="interactive"?0:1)-(effective(b)==="interactive"?0:1))||a.enqueue_seq-b.enqueue_seq;
  const byState={pending:0,blocked:1,reserved:2,running:3,completed:4,released:5};
  const sortRows=(a,b)=>byState[a.state]-byState[b.state]||(a.state==="pending"?comparePending(a,b):a.enqueue_seq-b.enqueue_seq);
  let selected=[...sessions].sort(sortRows)[0]||null;
  let rowsById=new Map(),query="",hostFilter="all",stateFilter="all",page=0;
  const PAGE=10;

  $("snapshot-sequence").textContent="Sequence "+m.sequence+" · no capture time";
  $("surge-title").textContent=pending+" waiting / "+sessions.length+" requests";
  $("surge-caption").textContent="Controlled fixture admission: "+allocated+" reservations or running acknowledgments; no actual process launches.";
  for(const [label,n,key] of [["Waiting",pending,"pending"],["Accounted",allocated,"allocated"],["Blocked",counts.blocked,"blocked"],["Historical",ended,"terminal"]]){
    const block=make("div","legend-block");block.append(make("span","legend-val",n),make("span","legend-label",label));$("surge-legend").append(block);
    const seg=make("span","seg "+key);
    if(n>0){seg.style.flexGrow=String(n);seg.style.flexBasis="0";$("surge-bar").append(seg);}
  }
  $("surge-foot").textContent=counts.reserved+" reserved · "+counts.running+" fixture running · 0 observed live launches";
  $("fleet-count").textContent=hosts.length+" fixture host"+(hosts.length===1?"":"s");
  function lane(label,n,total,formatted) {
    const div=make("div","lane"),top=make("div","lane-top"),track=make("div","lane-track"),
      fill=make("span","lane-fill"+(n===total?" full":""));
    top.append(make("span","",label),make("b","",formatted));
    fill.style.width=String(100*n/total)+"%";track.append(fill);div.append(top,track);
    return div;
  }
  for(const h of hosts){
    const card=make("article","host-card"),top=make("div","host-top"),title=make("div","");
    title.append(make("small","","Host alias"),make("h3","",h.host_id));
    const pressure=h.pending_mib>h.capacity_mib-h.reserved_mib||h.counts.pending>h.slots-h.reserved_slots||h.starting_slots===h.startup_slots;
    top.append(title,make("span","host-badge"+(pressure?" pressure":""),pressure?"Queue pressure":"Fixture budget"));
    card.append(top,
      lane("Memory budget",h.reserved_mib,h.capacity_mib,memory(h.reserved_mib)+" / "+memory(h.capacity_mib)),
      lane("Reserved slots",h.reserved_slots,h.slots,h.reserved_slots+" / "+h.slots),
      lane("Startup slots",h.starting_slots,h.startup_slots,h.starting_slots+" / "+h.startup_slots));
    const bottom=make("div","host-bottom");
    for(const [label,value] of [["Pending demand",memory(h.pending_mib)+" · "+h.counts.pending+" waiting"],["Physical RAM / processes","Unknown"],["Interactive streak",h.interactive_streak+" / "+h.max_interactive_streak],["Recorded interactive waiting",h.pending_interactive]]){
      const x=make("div","");x.append(make("small","",label),make("strong","",value));bottom.append(x);
    }
    card.append(bottom);$("host-list").append(card);
    const opt=make("option","",h.host_id);opt.value=h.host_id;$("host-filter").append(opt);
  }
  function fits(t){
    const stateOk=stateFilter==="all"||stateFilter===t.state||
      stateFilter==="allocated"&&active.has(t.state)||stateFilter==="terminal"&&terminal.has(t.state);
    const identity=[t.request_id,t.host_id,t.repo_id,t.workspace_id,t.session_id,t.provider].join(" ").toLowerCase();
    return stateOk&&(hostFilter==="all"||hostFilter===t.host_id)&&(!query||identity.includes(query));
  }
  function visibleRows(){return sessions.filter(fits).sort(sortRows);}
  function previewPosition(t){
    return [...pendingRows].sort(comparePending).findIndex(x=>x.request_id===t.request_id)+1;
  }
  function updateNotice(){
    const changed=priorityMap.size, visible=selected&&fits(selected);
    $("preview-notice").textContent=(changed?changed+" local priority override"+(changed===1?"":"s")+". Preview ordering only; scheduler fairness, startup and memory decisions are unchanged.":"Local display uses recorded priorities. Scheduler order not inferred.")+(selected&&!visible?" Selected request is outside the filters; exact detail remains pinned.":"");
    $("reset-priorities").disabled=!changed;
  }
  function returnToQueue(){
    const row=selected&&rowsById.get(selected.request_id);
    const target=row||$("query");
    target.focus({preventScroll:true});target.scrollIntoView({block:"nearest",behavior:"auto"});
  }
  function choose(t){
    selected=t;drawRows();drawInspector();
    if(window.matchMedia("(max-width:1050px)").matches){
      $("inspector").focus({preventScroll:true});$("inspector").scrollIntoView({block:"start",behavior:"auto"});
    }else{
      const node=rowsById.get(t.request_id);if(node)node.focus({preventScroll:true});
    }
  }
  function drawRows(){
    const rows=visibleRows(),pages=Math.max(1,Math.ceil(rows.length/PAGE));
    page=Math.min(Math.max(page,0),pages-1);
    $("queue-count").textContent=rows.length+" of "+sessions.length+" matched"+(selected&&!fits(selected)?" · selection pinned":"");
    $("page-info").textContent="Page "+(page+1)+" of "+pages;
    $("prev-page").disabled=page===0;$("next-page").disabled=page+1>=pages;
    $("request-list").replaceChildren();rowsById=new Map();
    for(const t of rows.slice(page*PAGE,(page+1)*PAGE)){
      const row=button("","request-row");
      row.setAttribute("aria-pressed",String(selected===t));
      row.setAttribute("aria-controls","inspector");
      rowsById.set(t.request_id,row);
      const who=make("div",""),requested=make("strong","",t.request_id);
      who.append(requested,make("small","",t.host_id+" / "+t.workspace_id),make("small","",t.session_id+" · "+t.provider));
      const pr=make("div","priority "+effective(t),effective(t)==="interactive"?"Interactive":"Background");
      if(t.state==="pending")pr.append(make("small","","Preview #"+previewPosition(t)));
      if(priorityMap.has(t.request_id))pr.append(make("small","","Local change"));
      row.append(who,make("span","demand",memory(t.memory_mib)),pr,statePill(t.state));row.addEventListener("click",()=>choose(t));
      $("request-list").append(row);
    }
    if(!rows.length)$("request-list").append(make("p","empty","No fixture requests match this view."));
    updateNotice();
  }
  $("query").addEventListener("input",e=>{query=e.target.value.trim().toLowerCase();page=0;drawRows();});
  $("host-filter").addEventListener("change",e=>{hostFilter=e.target.value;page=0;drawRows();});
  $("state-filter").addEventListener("change",e=>{stateFilter=e.target.value;page=0;drawRows();});
  $("prev-page").addEventListener("click",()=>{page--;drawRows();});
  $("next-page").addEventListener("click",()=>{page++;drawRows();});
  $("reset-priorities").addEventListener("click",()=>{priorityMap.clear();page=0;drawRows();drawInspector();});
  document.querySelector(".controls").addEventListener("submit",e=>e.preventDefault());
  function item(k,value){
    const x=make("div","identity-item");
    x.append(make("small","",k),make("b","",value===null||value===undefined?"Unknown":value));
    return x;
  }
  function drawInspector(){
    const panel=$("inspector");panel.replaceChildren();
    if(!selected){panel.append(make("p","empty","No request selected."));return;}
    const t=selected,h=hostById.get(t.host_id),back=button("← Back to queue","outline back-button");
    back.addEventListener("click",returnToQueue);
    panel.append(back,make("p","label","Request alias · exact within this view"));
    const head=make("div","inspect-head");head.append(make("h2","",t.request_id),statePill(t.state));panel.append(head);
    const note=make("div","inspect-callout");
    note.append(make("strong","",describe(t)),make("p","",hints[t.state]));panel.append(note);
    const details=make("div","identity-grid");
    for(const [label,value] of [["Host alias",t.host_id],["Repository alias",t.repo_id],["Workspace alias",t.workspace_id],["Session alias",t.session_id],["Provider",t.provider],["Requested memory",memory(t.memory_mib)],["Enqueue sequence",t.enqueue_seq],["Reservation alias",t.reservation_id]])details.append(item(label,value));
    panel.append(details);
    const prioritySection=make("section","section-small");
    prioritySection.append(make("h3","","Priority preview"),make("p","","Recorded: "+t.priority+". "+(t.state==="pending"?"Display order: "+effective(t)+" (#"+previewPosition(t)+" among waiting requests).":"Only pending requests can be rearranged in this preview.")));
    const row=make("div","preview-row"),choice=make("select","priority-choice");
    choice.setAttribute("aria-label","Local preview priority");
    for(const value of ["interactive","background"]){const opt=make("option","",value==="interactive"?"Interactive":"Background");opt.value=value;choice.append(opt);}
    choice.value=effective(t);choice.disabled=t.state!=="pending";
    const apply=button("Apply local preview","preview-button");apply.disabled=t.state!=="pending";
    apply.addEventListener("click",()=>{
      if(t.state!=="pending"||!["interactive","background"].includes(choice.value))return;
      if(choice.value===t.priority)priorityMap.delete(t.request_id);else priorityMap.set(t.request_id,choice.value);
      page=0;drawRows();drawInspector();$("inspector").focus({preventScroll:true});
    });
    row.append(choice,apply);
    prioritySection.append(row,make("p","tiny","Illustrative interactive-first display; the real governor's fairness, budgets and dispatch order are not recalculated."));
    panel.append(prioritySection);
    const capacitySection=make("section","section-small");
    capacitySection.append(make("h3","","Scope & capability"),make("p","","Host fixture has "+memory(h.capacity_mib-h.reserved_mib)+" unreserved budget and "+(h.slots-h.reserved_slots)+" unreserved slots. Freshness unknown; live readiness and authorization false."));
    const locked=button("Start / resume unavailable");locked.disabled=true;const lockedRow=make("div","preview-row");lockedRow.append(locked);capacitySection.append(lockedRow);
    capacitySection.append(make("p","tiny","No command, permission, termination or external message is connected."));
    panel.append(capacitySection);
  }

  let advisoryCount=0;
  function advisory(title,text){
    advisoryCount++;
    const box=make("article","advisory"),label=make("strong","");
    label.append(make("span","advisory-icon","!"),make("span","",title));
    box.append(label,make("p","",text));$("advisory-list").append(box);
  }
  for(const h of hosts){
    const spare=h.capacity_mib-h.reserved_mib;
    if(h.pending_mib>spare)advisory("Memory demand · "+h.host_id,memory(h.pending_mib)+" requested in queue versus "+memory(spare)+" of unreserved fixture budget. Waiting demand is not measured memory usage.");
    const avail=h.slots-h.reserved_slots;
    if(h.counts.pending>avail)advisory("Slot demand · "+h.host_id,h.counts.pending+" waiting versus "+avail+" unreserved fixture slot"+(avail===1?"":"s")+". Pressure only; no prediction of actual start order.");
    if(h.starting_slots===h.startup_slots)advisory("Startup ceiling · "+h.host_id,h.starting_slots+" of "+h.startup_slots+" fixture startup slots accounted for; physical process count unknown.");
  }
  // Multiple states in one exact worktree are a review hint, not proof of collision.
  const workspaces=new Map();
  for(const t of sessions.filter(t=>active.has(t.state))){
    const key=JSON.stringify([t.host_id,t.workspace_id]);
    if(!workspaces.has(key))workspaces.set(key,[]);
    workspaces.get(key).push(t);
  }
  for(const group of workspaces.values())if(group.length>1){
    const t=group[0];
    const repos=new Set(group.map(x=>x.repo_id));
    if(repos.size>1)advisory("Workspace owner ambiguity · "+t.workspace_id,group.length+" allocated fixture sessions on "+t.host_id+" share a workspace alias but report "+repos.size+" different repository aliases. Verify exact owner; no runtime conflict proven.");
    else advisory("Concurrent workspace · "+t.workspace_id,group.length+" distinct fixture sessions on "+t.host_id+" / "+t.repo_id+" with same workspace alias. Check shared resources; no runtime conflict proven.");
  }
  if(!advisoryCount)$("advisory-list").append(make("p","empty","No budget pressure identified in this snapshot. Isolation remains unknown."));
  drawRows();drawInspector();
})();
