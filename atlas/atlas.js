const $=id=>document.getElementById(id), map=$('map'), world=$('world')
const esc=value=>String(value).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')
const xy=s=>[173.20508*(s.q+s.r/2),150*s.r]
let data,selected,sites,scale,cx,cy,mid,drag
const layers={Grid:true,Names:true,Surveys:true,Journey:false,Approach:false,Resources:false,Development:false}
const icons={
 fort:'M-20 16V-15H-15V-10H-10V-15H-5V-4H5V-15H10V-10H15V-15H20V16H5V8Q0 1 -5 8V16Z M0 -4V-22L10 -18L0 -14',
 post:'M-20 -1L0 -18L20 -1H15V16H-15V-1ZM-5 16V3H5V16M-15 -1H15',
 camp:'M-19 15L5 -18M19 15L-5 -18M-19 15H19M-7 15L0 -2L7 15',
 tree:'M-5 19L-2 5L-13 -1Q-26 -1 -17 -12Q-18 -20 -7 -17Q1 -27 8 -16Q21 -19 17 -9Q27 1 10 2L3 6L6 19ZM-2 5L-4 -10M2 5L10 -8',
 mine:'M-18 17L-13 -9H13L18 17M-20 -10V-16H20V-10ZM-9 17V-1H9V17M-22 17H22',
 leaf:'M-13 13Q-25 -10 17 -18Q18 20 -13 13L9 -10M-13 13L-19 20M-3 2V-7M-6 6L6 5'
}
const path=d=>'<path d="'+d+'"/>'
function terrain(s){
 let a='',seed=47+s.r*7+s.q
 function rnd(){seed=(seed*16807+2147483647)%2147483647;return seed/2147483647}
 for(let i=0;i<105;i++){
  let x=rnd()*152-76,y=rnd()*160-80
  if(Math.abs(y)+.58*Math.abs(x)>85 || Math.hypot(x,y)<35)continue
  let forest=s.terrain==='Forest',hill=s.terrain==='Hills'
  let d=forest?'M0 7V2M-6 3L-2 -3H-4L0 -11L5 -3H3L7 3Z':hill?'M-11 3Q0 -10 11 3M-5 3L0 -2M0 3L3 0':'M-5 0L-2 4M0 4V-3M2 4L5 -1'
  a+='<g transform="translate('+x+' '+y+') scale('+(.5+rnd()*.65)+')" fill="'+(forest?'#386a53':'none')+'" stroke="#3e4933" opacity=".56" stroke-width="1.6">'+path(d)+'</g>'
 }
 return a
}
function fit(){
 if(!data)return
 if($('atlasView').hidden){needsFit=true;return}
 let pts=Object.values(sites).map(xy),xs=pts.map(p=>p[0]),ys=pts.map(p=>p[1])
 mid=(Math.max(...xs)+Math.min(...xs))/2
 let w=map.clientWidth,compact=w<680
 map.parentNode.classList.toggle('compact',compact)
 let top=compact?61:0,h=map.clientHeight-48-top-(compact?48:0)
 scale=Math.min((w-28)/(Math.max(...xs)-Math.min(...xs)+440),(h-44)/(Math.max(...ys)-Math.min(...ys)+200))
 cx=w/2-mid*scale;cy=top+h/2-(Math.min(...ys)+Math.max(...ys))/2*scale
 draw()
}
const painted = new Set(['oleg','radish','thorn','sycamore','sootscale','fort','plains','north-plains','thorn-hills','western-hills'])
const rivers = 'M-202 202Q-174 227 -191 244T-194 277C-190 301 -155 302 -152 323S-123 332 -128 362S-113 382 -116 404C-118 433 -76 416 -83 455S-76 467 -91 499Q-100 516 -53 548 M245 530C218 552 242 573 212 601S171 618 150 626S130 637 114 632L68 620 M-16 654Q-6 663 -30 682T-43 714L-61 800 M-186 764Q-146 749 -141 772T-120 801'
const lake='M-142 780 Q-114 794 -100 796T-60 787Q-48 783 -20 811L32 870H-175Z'
const road='M-102 -97 Q-80 -67 -47 -59T0 -38Q8 -52 26 -55T110 -72'
function geography(){
 let art='<g class="cartography" clip-path="url(#known)"><image href="/relief.jpg" x="-270" y="-105" width="540" height="960"/>'
 for(let [d,colors] of [[road,[[10,'#7d552f'],[7,'#e7b163'],[2,'#ffda90']]],[rivers,[[15,'#a2a267'],[11,'#386568'],[8,'#5ca7b8'],[3,'#91c8cc']]]]){
  for(let [w,c] of colors) art+='<path fill="none" d="'+d+'" stroke="'+c+'" stroke-width="'+w+'" stroke-linejoin="round"/>'
 }
 art+='<path d="'+lake+'" fill="#589dad" stroke="#447a81" stroke-width="2"/><path d="M-134 791Q-91 810 -64 793T-18 821" fill="none" stroke="#94ced2" stroke-width="3"/>'
 if(layers.Names){
  art+='<g class="watername"><text transform="translate(-123 375) rotate(61)">Thorn River</text><text transform="translate(117 666) rotate(-17)">Shrike River</text><text transform="translate(-39 -26) rotate(-7)" textLength="117" lengthAdjust="spacingAndGlyphs" fill="#593d21" font-size="13">South Rostland Road</text></g>'
 }
 return art+'</g>'
}
function draw(){
 if(!data)return
 let grid=layers.Grid?'<rect x="-200000" y="-200000" width="400000" height="400000" fill="url(#grid)"/>':''
 let tiles='',markers='',labels='',used=[],clip=''
 for(let [id,s] of Object.entries(sites)){
  let [x,y]=xy(s),here=id===data.here,active=id===selected,pass=s.icon==='passage'
  let loc='translate('+x+' '+y+')',gold='#ffcf72',ink='#132e30'
  let start='<g transform="'+loc+'" data-site="'+id+'" class="site">'
  if(painted.has(id))clip+='<path transform="'+loc+'" d="M0 -100.5L87 -50.25V50.25L0 100.5L-87 50.25V-50.25Z"/>'
  else tiles+=start+'<use href="#hex" fill="url(#'+(s.terrain==='Forest'?'woods':'land')+')"/>'+terrain(s)+'</g>'
  markers+=start+'<use class="boundary" href="#hex" fill="transparent" stroke="'+(layers.Grid?'#fff6d6':'none')+'" stroke-opacity=".74" stroke-width="2"/>'
  if(active)markers+='<use href="#hex" transform="scale(.97)" fill="none" stroke="#fff3b2" stroke-width="5"/>'
  if(!pass)markers+='<g transform="scale(.83)"><circle r="27" fill="'+ink+'" stroke="'+(here?gold:'#fff5d4')+'" stroke-width="3"/><g stroke="'+(here?gold:'#fff5d4')+'" stroke-width="3" fill="none" stroke-linejoin="round" stroke-linecap="round">'+path(Object.hasOwn(icons,s.icon)?icons[s.icon]:icons.post)+'</g></g>'
  if(here)markers+='<path d="M0 -78L16 -54L0 -29L-16 -54Z" fill="'+gold+'" stroke="'+ink+'" stroke-width="4"/>'
  if(layers.Surveys){
   let symbol=s.surveyed?'✓':pass?'◇':'○'
   markers+='<circle cx="-52" cy="-38" r="14" fill="'+(s.surveyed?'#165949':ink)+'" stroke="#fff6da" stroke-width="2"/><text x="-52" y="-30" text-anchor="middle" font-size="23" fill="white">'+symbol+'</text>'
  }
  markers+='</g>'
  if(pass && !active)continue
  let line=[layers.Resources&&s.resources?'Resource':'',layers.Development&&s.upgrades?'Improvements':'',layers.Development&&s.claim?s.claim:''].filter(Boolean).join(' · ')
  if(!layers.Names&&!line)continue
  let title=layers.Names?s.name:line
  if(!layers.Names)line=''
  let fs=map.clientWidth<500?11:map.clientWidth<800?13:15
  let width=Math.max(title.length*fs*.54,line.length*6.6)+23,h=line?48:30
  let side=x<mid?-1:1,ax=cx+x*scale,ay=cy+y*scale
  let lx=ax+side*58*scale-(side<0?width:0),ly=ay-h/2
  if(ax<0||ax>map.clientWidth||ay<0||ay>map.clientHeight)continue
  lx=Math.max(4,Math.min(lx,map.clientWidth-width-4))
  if((side<0?lx+width-ax:ax-lx)>-30*scale){
   let flip=ax-side*42*scale-(side>0?width:0)
   if(flip>=4&&flip+width<map.clientWidth-4)lx=flip
   else ly=ay+40*scale
  }
  while(used.some(([a,b,w,k])=>lx<a+w&&lx+width>a&&ly<b+k+3&&ly+h+3>b))ly+=h+3
  used.push([lx,ly,width,h])
  labels+='<g class="site" data-site="'+id+'" tabindex="0" role="button" aria-label="'+esc(s.name)+'" transform="translate('+lx+' '+ly+')"><rect class="plate" width="'+width+'" height="'+h+'" rx="4" fill="'+(active?ink:'#fff0ce')+'" fill-opacity=".95" stroke="'+(here?gold:'#997b46')+'"/><text x="'+width/2+'" y="20" font-family="Georgia" text-anchor="middle" font-size="'+fs+'" fill="'+(active?'#fff3c4':'#352d1e')+'">'+esc(title)+(line?'<tspan x="'+width/2+'" dy="17" font-size="12">'+esc(line)+'</tspan>':'')+'</text></g>'
 }
 const legs=layers.Approach?data.route.slice(data.route.lastIndexOf('oleg',data.route.indexOf('fort')) ,data.route.indexOf('fort')+1):data.route
 const journey=legs.map(id=>xy(sites[id]).join(',')).join(' ')
 let route=layers.Journey||layers.Approach?'<g pointer-events="none"><polyline fill="none" stroke="#fff1b5" stroke-width="8" points="'+journey+'"/><polyline fill="none" stroke="#922e19" stroke-width="5" stroke-dasharray="10 7" points="'+journey+'"/></g>':''
 world.innerHTML='<defs><clipPath id="known">'+clip+'</clipPath></defs><g transform="translate('+cx+' '+cy+') scale('+scale+')">'+grid+tiles+geography()+route+markers+'</g>'+labels
}
function show(id,center=false){
 selected=id
 let s=sites[id]
 if(center){
  let [x,y]=xy(s)
  cx=map.clientWidth/2-x*scale;cy=map.clientHeight/2-24-y*scale
 }
 let html='<small>'+esc(s.terrain)+' &nbsp; / &nbsp; Hex '+s.q+', '+s.r+'</small><h2>'+esc(s.name)+'</h2>'+(s.surveyed?'<span class="done">✓ Surveyed</span>':s.icon==='passage'?'<span>Passed through · Unsurveyed</span>':'<span>Visited · Unsurveyed</span>')+'<span>'+esc(s.claim||'Unclaimed')+'</span>'
 if(Number.isInteger(s.sceneId)&&s.sceneId>0)html+='<div class="vtt-link-row"><a class="vtt-link" href="http://localhost:3001/?scene='+encodeURIComponent(s.sceneId)+'" target="_blank" rel="noopener">⚔ Open Tactical Scene in Arena VTT (#'+s.sceneId+')</a></div>'
 for(let [key,label] of Object.entries({notes:'Field notes',people:'Residents & contacts',resources:'Resources',upgrades:'Structures & improvements',objectives:'Objectives',threats:'Threats',rumors:'Unverified reports'})){
  if(s[key]||['upgrades','resources'].includes(key))html+='<div><small>'+label+'</small><p>'+esc(s[key]||'None recorded')+'</p></div>'
 }
 if(s.events.length)html+='<div><small>Encounter history</small><ul>'+s.events.slice().reverse().map(e=>'<li>'+esc(e)+'</li>').join('')+'</ul></div>'
 $('detail').innerHTML=html
 document.querySelector('aside').scrollTop=0
 draw()
}
function find(){
 if(!data)return
 let term=$('query').value.trim().toLowerCase()
 $('results').hidden=false
 $('results').innerHTML=Object.entries(sites).filter(([,s])=>Object.values(s).flat().join(' ').toLowerCase().includes(term)).map(([id,s])=>'<button data-site="'+id+'">'+esc(s.name)+'</button>').join('')||'No matching places'
}
$('query').oninput=$('query').onfocus=find
$('query').onkeydown=e=>{
 if(e.key==='Escape')$('results').hidden=true
 if(e.key==='Enter'&&!$('results').hidden)$('results').querySelector('button')?.click()
}
document.addEventListener('click',e=>{
 if(!e.target.closest('#search'))$('results').hidden=true
 if(!e.target.closest('#layers'))options(false)
 let id=e.target.closest('#results button')?.dataset.site
 if(id){$('results').hidden=true;$('query').value='';show(id,true)}
})
function options(open){$('options').hidden=!open;$('toggle').setAttribute('aria-expanded',open)}
$('toggle').onclick=()=>options($('options').hidden)
for(let key in layers){
 let label=document.createElement('label')
 label.innerHTML='<input type="checkbox" '+(layers[key]?'checked':'')+'> '+(key==='Journey'?'All trips (est.)':key==='Approach'?'Fort ride (est.)':key)
 label.firstChild.name=key
 label.firstChild.onchange=e=>{
  layers[key]=e.target.checked
  if(layers[key]&&['Journey','Approach'].includes(key)){
   let other=key==='Journey'?'Approach':'Journey'
   layers[other]=false
   document.getElementsByName(other)[0].checked=false
  }
  draw()
 }
 $('options').append(label)
}
function zoom(f,x=map.clientWidth/2,y=map.clientHeight/2){
 if(!data)return
 f=Math.min(4,Math.max(.08,scale*f))/scale
 cx=x+(cx-x)*f;cy=y+(cy-y)*f;scale*=f;draw()
}
$('plus').onclick=()=>zoom(1.25)
$('minus').onclick=()=>zoom(.8)
$('fit').onclick=fit
$('locate').onclick=$('party').onclick=()=>{if(data)show(data.here,true)}
map.onwheel=e=>{e.preventDefault();let b=map.getBoundingClientRect();zoom(e.deltaY<0?1.15:1/1.15,e.clientX-b.left,e.clientY-b.top)}
map.onpointerdown=e=>{
 if(!data)return
 drag={x:e.clientX,y:e.clientY,cx,cy,id:e.target.closest('[data-site]')?.dataset.site}
 map.setPointerCapture(e.pointerId)
}
map.onpointermove=e=>{
 if(!drag)return
 let dx=e.clientX-drag.x,dy=e.clientY-drag.y
 if(Math.hypot(dx,dy)>4)drag.moved=true
 if(drag.moved){cx=drag.cx+dx;cy=drag.cy+dy;draw()}
}
map.onpointerup=()=>{if(drag?.id&&!drag.moved)show(drag.id);drag=null}
map.onpointercancel=()=>drag=null
map.onkeydown=e=>{if(e.key==='Enter'&&e.target.dataset.site)show(e.target.dataset.site)}
window.onresize=fit
async function refresh(){
 try{
  let res=await fetch('/api/v1/atlas',{signal:AbortSignal.timeout(4500)})
  if(!res.ok)throw Error()
  let next=await res.json()
  const legacy=!next.quests
  if(legacy)next.quests=JSON.parse($('quests299').content.textContent)
  if(data?.revision!==next.revision || data.legacy!==legacy){
   next.legacy=legacy
   let moved=data?.here!==next.here
   data=next;sites=data.sites
   renderQuests()
   $('party').textContent='◆   Party  ·  '+data.position
   $('when').textContent=data.time.split('. ')[0]
   $('stats').textContent=Object.keys(sites).length+' traveled hexes   ·   '+Object.values(sites).filter(s=>s.surveyed).length+' surveyed   ·   12 mi / hex'
   if(moved)fit()
   show(moved?data.here:selected)
   if(!$('results').hidden)find()
  }
  $('sync').textContent=legacy && data.revision>299?'Restart atlas · Quests at 299':'●  Live · Save '+data.revision
 }catch{$('sync').textContent=data?'Offline · Last save '+data.revision:'Save unavailable'}
 finally{setTimeout(refresh,3500)}
}

let needsFit=false, statusFilter='All'
function switchView(quests){
 $('atlasView').hidden=quests
 $('questView').hidden=!quests
 $('atlasTab').setAttribute('aria-pressed',String(!quests))
 $('questTab').setAttribute('aria-pressed',String(quests))
 if(!quests && needsFit){needsFit=false;fit()}
 window.scrollTo(0,0)
}
$('atlasTab').onclick=()=>switchView(false)
$('questTab').onclick=()=>switchView(true)

function renderQuests(){
 if(!data)return
 const term=$('questQuery').value.toLowerCase().trim()
 const matches=Object.values(data.quests).filter(q=>
  [q.title,q.note,q.status,sites[q.site]?.name].join(' ').toLowerCase().includes(term))
 const groups=['Started','Known','Unresolved','Recurring','On hold','Completed','Failed','Abandoned']
 const counts={All:matches.length}
 let html=''
 for(const status of groups){
  const rows=matches.filter(q=>q.status===status)
  if(!Object.values(data.quests).some(q=>q.status===status))continue
  counts[status]=rows.length
  if(!rows.length || (statusFilter!=='All' && statusFilter!==status))continue
  html+='<h2>'+status+' · '+rows.length+'</h2>'
  for(const q of rows){
   const pin=q.site?'<button data-place="'+esc(q.site)+'" aria-label="Show '+esc(sites[q.site].name)+' on map">◎ '+esc(sites[q.site].name)+'</button>':''
   html+='<div class="quest"><div><h3>'+esc(q.title)+'</h3><p>'+esc(q.note)+'</p></div>'+pin+'</div>'
  }
 }
 if(!(statusFilter in counts)){statusFilter='All';return renderQuests()}
 const focused=$('filters').contains(document.activeElement)
 $('filters').innerHTML=Object.entries(counts).map(([name,count])=>
  '<button aria-pressed="'+(name===statusFilter)+'" data-status="'+name+'">'+name+' <b>'+count+'</b></button>').join('')
 if(focused)$('filters').querySelector('[aria-pressed=true]').focus({preventScroll:true})
 $('questList').innerHTML=html||'<p>No matching quests. Try another status or search term.</p>'
}
$('filters').onclick=e=>{
 const button=e.target.closest('button')
 if(button){statusFilter=button.dataset.status;renderQuests()}
}
$('questQuery').oninput=renderQuests
$('questList').onclick=e=>{
 const button=e.target.closest('[data-place]')
 if(!button)return
 switchView(false)
 show(button.dataset.place,true)
 $('atlasTab').focus({preventScroll:true})
}
refresh()
