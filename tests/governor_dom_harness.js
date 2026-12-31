/* Actual production JS in a deterministic minimal DOM. No layout claims. */
"use strict";
const fs=require("node:fs"), vm=require("node:vm"), assert=require("node:assert/strict");
const raw=fs.readFileSync(process.argv[2],"utf8");
const script=fs.readFileSync(process.argv[3],"utf8");
const source=JSON.parse(raw);
let focused=null;
class Node{
  constructor(tag){this.tag=tag;this.children=[];this.listeners={};this.attrs={};this.style={};this.value="";this.disabled=false;this._text="";}
  set textContent(v){this.children=[];this._text=String(v);}
  get textContent(){return this._text+this.children.map(c=>c.textContent).join("");}
  append(...items){this.children.push(...items);}
  replaceChildren(...items){this.children=items;this._text="";}
  setAttribute(k,v){this.attrs[k]=v;}
  addEventListener(k,v){this.listeners[k]=v;}
  focus(){focused=this;}
  scrollIntoView(){}
  click(){if(!this.disabled&&this.listeners.click)this.listeners.click();}
}
const names=["governor-model","snapshot-sequence","surge-title","surge-caption","surge-legend","surge-bar","surge-foot","fleet-count","host-list","reset-priorities","preview-notice","query","host-filter","state-filter","queue-count","page-info","prev-page","next-page","request-list","inspector","advisory-list"];
const ids=Object.fromEntries(names.map(x=>[x,new Node("div")]));
ids["host-filter"].value="all";ids["state-filter"].value="all";
ids["governor-model"].textContent=raw;
const form=new Node("form");
const document={getElementById:n=>ids[n],createElement:tag=>new Node(tag),querySelector:s=>s===".controls"?form:null};
vm.runInNewContext(script,{document,window:{matchMedia:()=>({matches:true})},JSON,Set,Map,String,Number,Object,Math});
const recursive=(x,p)=>x.children.flatMap(c=>[...(p(c)?[c]:[]),...recursive(c,p)]);
const find=(x,p)=>recursive(x,p)[0];
const btn=(x,label)=>find(x,b=>b.tag==="button"&&b.textContent.includes(label));
const requests=ids["request-list"],inspector=ids.inspector;
assert.equal(ids["host-list"].children.length,source.hosts.length);
const countPending=source.sessions.filter(x=>x.state==="pending").length;
assert.equal(ids["surge-title"].textContent,countPending+" waiting / "+source.sessions.length+" requests");
assert(ids["snapshot-sequence"].textContent.includes("no capture time"));
assert(ids["host-list"].textContent.includes("Physical RAM / processesUnknown"));
assert(ids["surge-caption"].textContent.includes("no actual process launches"));
assert(requests.children.length<=10);
assert(ids["advisory-list"].textContent.includes("Slot demand"));
assert(ids["advisory-list"].textContent.includes("Memory demand"));
if(process.argv[4]==="ambiguity"){
  assert(ids["advisory-list"].textContent.includes("Workspace owner ambiguity"));
  assert(ids["advisory-list"].textContent.includes("2 different repository aliases"));
}
assert(btn(inspector,"Start / resume unavailable").disabled);
const pending=source.sessions.find(x=>x.state==="pending"&&x.priority==="background");
assert(pending);
ids.query.value=pending.request_id;ids.query.listeners.input({target:ids.query});
assert(requests.textContent.includes(pending.request_id));
const exactRow=requests.children.find(b=>b.children[0].children[0].textContent===pending.request_id);
assert(exactRow);
exactRow.click();
for(const k of ["host_id","repo_id","workspace_id","session_id","provider","request_id"])assert(inspector.textContent.includes(pending[k]));
assert.equal(focused,inspector);
const select=find(inspector,n=>n.tag==="select"),apply=btn(inspector,"Apply local preview");
assert(!apply.disabled);
assert.equal(select.value,"background");
select.value="interactive";apply.click();
assert(ids["preview-notice"].textContent.includes("1 local priority override"));
assert(inspector.textContent.includes("Recorded: background. Display order: interactive"));
assert(requests.textContent.includes("Local change"));
assert.equal(ids["governor-model"].textContent,raw,"source unchanged");
ids["reset-priorities"].click();
assert(inspector.textContent.includes("Recorded: background. Display order: background"));
assert(!requests.textContent.includes("Local change"));
btn(inspector,"Back to queue").click();
assert.equal(focused,requests.children.find(b=>b.attrs["aria-pressed"]==="true"));
ids.query.value="not-a-request";ids.query.listeners.input({target:ids.query});
assert(requests.textContent.includes("No fixture requests"));
assert(ids["preview-notice"].textContent.includes("selection")||ids["preview-notice"].textContent.includes("Selected request"));
assert(inspector.textContent.includes(pending.request_id),"pinned detail preserved");
ids.query.value="";ids.query.listeners.input({target:ids.query});
assert(requests.children.length<=10);
ids["next-page"].click();
assert(ids["page-info"].textContent.startsWith("Page 2"));
assert(requests.children.length<=10);
ids["prev-page"].click();
ids["state-filter"].value="allocated";ids["state-filter"].listeners.change({target:ids["state-filter"]});
assert(requests.children.length>0 && requests.children.length<=10);
requests.children[0].click();
assert(btn(inspector,"Apply local preview").disabled);
assert(find(inspector,n=>n.tag==="select").disabled);
assert(btn(inspector,"Start / resume unavailable").disabled);
ids["host-filter"].value=source.hosts[1].host_id;ids["host-filter"].listeners.change({target:ids["host-filter"]});
assert(requests.children.every(b=>b.textContent.includes(source.hosts[1].host_id)));
let prevented=false;form.listeners.submit({preventDefault:()=>{prevented=true}});
assert(prevented,"filter form cannot submit");
console.log("DOM PASS: actual production script; fixture counts, bounded pagination, exact identity, host/filter, advisory, local priority reset, pinned selection/focus, disabled real action.");
