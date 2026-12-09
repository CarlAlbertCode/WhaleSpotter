(() => {
'use strict';
const $=id=>document.getElementById(id);
const {t}=window.WSLanguage;
const state={base:null,analysis:{zones:[],events:[]},live:null,ocean:null,oceans:{},oceanPoint:null,choosingOcean:false,bestOnly:false,areasOnly:false,modelStatus:null,map:null,zones:[],sightings:[],reporting:false,preyReporting:false,candidates:[],autoTimer:null,selectedTrack:null,reportCoord:null,reportKind:null};
state.heatMode='tour';try{if(localStorage.getItem('whaleHeatStyle')==='fixed')state.heatMode='fixed'}catch(e){}
const css={high:'#f28d6b',medium:'#edbd67',low:'#61bdde'};
const escapeHtml=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function note(id,text,error=false){$(id).textContent=text;$(id).className=error?'status-line bad':'status-line good'}
function ageMinutes(v){const ms=Date.now()-new Date(v.ts).getTime();return Number.isFinite(ms)?Math.max(0,Math.round(ms/60000)):null}
function visibleVessels(){return (state.live?.vessels||[]).filter(v=>{const age=ageMinutes(v);return age!==null&&age<=1440})}
const timeFormatters=new Map();
function norwayTime(value,seconds=false){
 if(!value)return t('unknown');const date=new Date(value);if(Number.isNaN(+date))return value;
 const locale=window.WSLanguage.get()==='no'?'nb-NO':'en-GB',key=locale+seconds;
 if(!timeFormatters.has(key))timeFormatters.set(key,new Intl.DateTimeFormat(locale,{day:'2-digit',month:'short',year:'numeric',hour:'2-digit',minute:'2-digit',...(seconds?{second:'2-digit'}:{}),timeZone:'Europe/Oslo'}));
 return timeFormatters.get(key).format(date)+' '+t('norway');
}
function shortNorwayTime(value){
 const date=new Date(value),locale=window.WSLanguage.get()==='no'?'nb-NO':'en-GB';
 if(Number.isNaN(+date))return t('unknown');
 const day=d=>new Intl.DateTimeFormat('sv-SE',{timeZone:'Europe/Oslo',year:'numeric',month:'2-digit',day:'2-digit'}).format(d);
 const today=day(new Date()),tomorrow=day(new Date(Date.now()+86400000)),selected=day(date);
 const when=selected===today?t('today'):selected===tomorrow?t('tomorrow'):new Intl.DateTimeFormat(locale,{timeZone:'Europe/Oslo',day:'numeric',month:'short'}).format(date);
 return when+', '+new Intl.DateTimeFormat(locale,{timeZone:'Europe/Oslo',hour:'2-digit',minute:'2-digit'}).format(date);
}
function setReportMode(active){
 state.reporting=active;$('reportMain').querySelector('.button-label').textContent=t(active?'cancel':'reportWhale');
 $('reportMain').setAttribute('aria-pressed',String(active));$('reportPickHint').hidden=!active;
 $('reportMain').querySelector('[data-icon]').innerHTML=window.WhaleIcons.svg(active?'close':'whale');
 $('mapNotice').style.display='none';syncNativeBack();
}
let nativeBackState;
function syncNativeBack(){
 const active=!!document.querySelector('dialog[open]')||!!(state.map&&!state.map.popup.hidden)||state.reporting||!$('layerPage').hidden;
 if(active!==nativeBackState){nativeBackState=active;try{window.WhaleSpotterAndroid?.setBackNavigationEnabled?.(active)}catch{}}
}
window.whaleAppHandleBack=()=>{
 const dialogs=[...document.querySelectorAll('dialog[open]')];
 if(dialogs.length){const dialog=dialogs[dialogs.length-1];const event=new Event('cancel',{cancelable:true});if(dialog.dispatchEvent(event))dialog.close();syncNativeBack();return true}
 if(state.map&&!state.map.popup.hidden){state.map.popup.hidden=true;state.map.queueFeatures();syncNativeBack();return true}
 if(state.reporting){setReportMode(false);return true}
 if(!$('layerPage').hidden){setMobileTab('spots');return true}
 return false;
};
new MutationObserver(syncNativeBack).observe(document.body,{subtree:true,attributes:true,attributeFilter:['open','hidden']});
function hasInternet(){try{return window.WhaleSpotterAndroid?.isOnline ? window.WhaleSpotterAndroid.isOnline() : navigator.onLine!==false}catch{return navigator.onLine!==false}}
async function api(url,options){const r=await fetch(url,options);let d;try{d=await r.json()}catch{throw Error(t('invalidResponse'))}if(!r.ok)throw Error(window.WSLanguage.get()==='no'?t('requestFailed'):(d.error||d.message||t('requestFailed')));return d}
let noticeTimer;
function mapMessage(message,persistent=false){const n=$('mapNotice');n.textContent=message;n.style.display='block';clearTimeout(noticeTimer);if(!persistent)noticeTimer=setTimeout(()=>n.style.display='none',4500)}
function setReportSaving(saving){
 $('saveReport').disabled=saving;$('saveReport').textContent=t(saving?'savingReport':'saveReport');
 $('reportForm').setAttribute('aria-busy',String(saving));
 $('reportSpecies').disabled=saving;$('reportNote').readOnly=saving;
 $('cancelReport').textContent=t(saving?'closeAction':'cancel');
}
function openReport(kind,coord){setReportMode(false);state.preyReporting=false;state.reportCoord=coord;state.reportKind=kind;state.reportId=Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,'0')).join('');$('logSighting').classList.remove('active');$('speciesField').hidden=kind==='herring';$('reportTitle').textContent=kind==='herring'?(window.WSLanguage.get()==='no'?'Rapporter sild':'Report herring'):(window.WSLanguage.get()==='no'?'Rapporter hval':'Report whale');$('reportPlace').textContent=t('reportAt',{lat:coord.lat.toFixed(4),lon:coord.lon.toFixed(4)});$('reportNote').value='';$('reportSpecies').value='Unknown';$('reportError').hidden=true;setReportSaving(false);$('reportDialog').showModal()}
function makeMap(){
 const host=$('map');
 try {
  let savedView;try{savedView=JSON.parse(localStorage.getItem('whalespotter-map-view'))}catch{}
  const usableView=Array.isArray(savedView?.center)&&savedView.center.length===2&&savedView.center.every(Number.isFinite)&&Math.abs(savedView.center[0])<=85&&Math.abs(savedView.center[1])<=180&&Number.isFinite(savedView.zoom);
  state.map=new WhaleMap(host,{
   center:usableView?savedView.center:[70.05,21.5],zoom:usableView?savedView.zoom:8,
   onClick:(coord,hit)=>{
    if(state.choosingOcean){state.choosingOcean=false;state.oceanPoint=coord;renderOceanLocation();loadOcean();$('sidebar').dataset.mobileView='forecast';setMobileTab('spots');return true}
    if(state.reporting){openReport('whale',coord);return true}
    if(hit?.heatCell){showEvidence(coord,hit.heatCell);return true}
    if(!hit)return true;
    return false;
   }
  });
  host.addEventListener('heatscalechange',renderHeatLegend);
  host.addEventListener('viewchange',()=>{renderLiveStatus();scheduleViewportForecast()});
  host.addEventListener('followpaused',()=>mapMessage(t('followPaused')));
 } catch(error){
  mapMessage(t('mapFailed',{error:error.message}),true);
  console.error('WhaleSpotter map:',error);
 }
}
function popupZone(z){
 const es=[...z.events].sort((a,b)=>b.day.localeCompare(a.day)||b.time.localeCompare(a.time));
 const vessels=[...new Set(es.map(e=>e.vessel))];
 const rows=es.slice(0,12).map(e=>'<div style="margin-top:6px">'+escapeHtml(e.day)+' '+escapeHtml(e.time)+' UTC · <b>'+escapeHtml(e.vessel)+'</b> · '+e.minutes+' min · '+e.speed+' kn'+(e.encounterProxy?' · '+t('proxyReason',{count:1}):'')+'</div>').join('');
 return '<div class="pophead">'+t('recentZone')+'</div><div class="popscore" style="color:'+css[z.level]+'">'+z.score+'/100 · '+t('behaviour')+'</div><div class="popmeta">'+t('slowSegments',{count:z.events.length})+' · '+t('tourVessels',{count:z.vessels})+'<br>'+t('latestEvidence')+': '+escapeHtml(z.lastDay)+'<br>'+t('coordinates')+': '+z.lat.toFixed(4)+'° N, '+z.lon.toFixed(4)+'° E'+(z.fishingNearby?'<br>'+t('fishingNearby',{count:z.fishingNearby}):'')+(z.herringReports?'<br>'+t('herringNearby',{count:z.herringReports}):'')+'</div><div class="poprule"></div><div style="font-size:11px"><b>'+t('evidence')+':</b> '+escapeHtml(vessels.join(', '))+rows+'</div><div class="poprule"></div><div class="popmeta">'+t('notWhale')+'</div>'
}
function paintZones(zones){
 if(!state.map)return;
 state.map.setData('recent',zones.map(z=>{
  const color=css[z.level]||css.low;
  return {type:'zone',lat:z.lat,lon:z.lon,meters:1700,
   color,fill:'rgba(87,194,195,.14)',popup:popupZone(z)};
 }));
}
async function drawTrack(v,focus=true){
 if(!state.map)return;
 try{
  const result=await api('/api/track?mmsi='+encodeURIComponent(v.mmsi)+'&hours='+encodeURIComponent($('trackWindow').value));
  const points=result.points||[];
  state.map.setData('track',points.length>=2?[{type:'line',points:points.map(p=>[p.lat,p.lon]),color:'#e7d198'}]:[]);
  if(focus){if(points.length>=2)state.map.fitBounds(points.map(p=>[p.lat,p.lon]),11);
  else state.map.setView([v.lat,v.lon],11);}
  state.selectedTrack=v.mmsi;
  note('fleetStatus',t('trackSaved',{name:v.name,count:points.length}));
 }catch(err){note('fleetStatus',err.message,true)}
}
function paintVessels(){
 if(!state.map||!state.base)return;
 const output={whale:[],candidate:[],fishing:[]};
 const vessels=visibleVessels().sort((a,b)=>Date.parse(a.ts)-Date.parse(b.ts));
 for(const v of vessels){
  if(!Number.isFinite(v.lat)||!Number.isFinite(v.lon))continue;
  const fresh=window.WhaleLive.isRecent(v,!state.live?.offline&&!state.feedError);
  const color=fresh?'#65d6cb':'#a6b2bf';
  const popup=()=>{
   const seconds=window.WhaleLive.ageSeconds(v);
   const elapsed=seconds===null?t('ageUnknown'):seconds<60?t('ageSeconds',{seconds}):seconds<3600?t('ageMinutes',{minutes:Math.floor(seconds/60)}):t('ageHoursMinutes',{hours:Math.floor(seconds/3600),minutes:Math.floor(seconds%3600/60)});
   const freshness='<div class="vessel-age '+(fresh?'recent':'old')+'">'+t(fresh?'recentPosition':'lastPosition')+' · '+elapsed+'</div>';
   const receiverKey={satellite:'aisSatellite',terra:'aisCoastal',offshore:'aisOffshore'}[v.receiver];
   const receiver=receiverKey?t(receiverKey):escapeHtml(v.receiver||'');
    return '<div class="pophead">'+escapeHtml(v.name)+'</div>'+freshness+
     '<div class="boat-facts"><div><strong>'+(v.speed==null?'—':v.speed+' <small>kn</small>')+'</strong><span>'+t('speedAtReport')+'</span></div><div><strong>'+(Number.isFinite(v.course)?v.course.toFixed(0)+'°':'—')+'</strong><span>'+t('vesselCourse')+'</span></div></div>'+
     '<div class="popmeta">'+norwayTime(v.ts,true)+'</div><details class="vessel-details"><summary>'+t('boatDetails')+'</summary><div class="popmeta">MMSI '+escapeHtml(v.mmsi)+
     '<br>'+t('vesselHeading')+': '+(Number.isFinite(v.heading)?v.heading.toFixed(0)+'°':'—')+'<br>'+v.lat.toFixed(4)+'° N, '+v.lon.toFixed(4)+'° E'+
     (v.callsign?'<br>'+t('vesselCallsign')+': '+escapeHtml(v.callsign):'')+(v.destination?'<br>'+t('vesselDestination')+': '+escapeHtml(v.destination):'')+
     '<br>'+escapeHtml(v.source||state.live?.source||'Saved AIS')+(receiver?' · '+receiver:'')+(v.updateMode?'<br>'+t(v.updateMode==='stream'?'streamedPosition':'snapshotPosition'):'')+'<p>'+t('trackShown')+'</p></div></details>';
  };
  output.whale.push({id:'ais:'+v.mmsi,type:'vessel',label:v.name||String(v.mmsi),lat:v.lat,lon:v.lon,radius:8,
   direction:Number.isFinite(v.heading)?v.heading:(v.speed>0.5?v.course:null),
   stale:!fresh,color,popup,actions:fresh&&state.map.boatBearing(v)!==null?[{label:t('followBoat'),run:()=>{state.map.followBoat(v)}}]:[],onSelect:()=>state.map.setData('track',[])});
 }
 for(const key of Object.keys(output))state.map.setData(key,output[key]);
 state.map.syncFollowing(vessels,!!state.live&&!state.live.offline&&!state.feedError);
}
const savedWhaleReports=new Map();
function reportKey(s){return s.requestId||[s.time,s.lat,s.lon].join(':')}
function whaleReports(){
 const reports=new Map((state.base?.sightings||[]).map(s=>[reportKey(s),s]));
 for(const [id,report] of savedWhaleReports)reports.set(id,report);
 return [...reports.values()];
}
function paintSightings(){
 if(!state.map)return;
 state.map.setData('sightings',whaleReports().map(s=>({
  id:'sighting:'+(s.requestId||[s.time,s.lat,s.lon].join(':')),type:'sighting',lat:s.lat,lon:s.lon,radius:10,color:'#a5dfba',
  popup:'<div class="pophead">'+t('reportedWhale',{species:escapeHtml(speciesName(s.species))})+'</div><div class="popmeta">'+
   norwayTime(s.time)+'<br>'+escapeHtml(s.note||t('noNote'))+'<br>'+t('userReport')+'</div>'
 })));
}
function speciesName(name){if(window.WSLanguage.get()==='en')return name;return ({Orca:'spekkhogger',Humpback:'knølhval','Humpback whale':'knølhval','Fin whale':'finnhval',Unknown:'ukjent'})[name]||name}
function renderLayers(){
 if(!state.map)return;
 for(const [key,id] of [['priority','showPriority'],['recent','showRecent'],
  ['whale','showWhale'],['candidate','showCandidates'],['fishing','showFishing'],
  ['sightings','showSightings']])
  state.map.setVisible(key,state.areasOnly ? key==='priority' : $(id).checked);
 state.map.setVisible('track',!state.areasOnly);state.map.setVisible('heatmap',$('showPriority').checked||state.areasOnly);state.map.setVisible('gfw',$('showGfw').checked&&!state.areasOnly);state.map.setVisible('recent',$('showRecent').checked);$('liveBoats').setAttribute('aria-pressed',String($('showWhale').checked));renderLiveStatus();
 state.map.setVisible('forecastPoint',!state.areasOnly);
 state.map.setBathymetry(!state.areasOnly&&$('showBathymetry').checked);
 heatStatus();
}
function areaKind(a){if(a.kind==='research habitat')return t('researchHabitat');return t(a.kind==='model habitat'?'modelHabitat':a.kind==='fishing activity'?'fishingActivity':a.kind==='whale report'?'reportActivity':'tourActivity')}
function areaReasons(a){if(a.kind==='research habitat')return [t(a.reason==='recent activity'?'reasonFresh':a.reason==='similar habitat'?(a.environmentUsed?'reasonEnvironmentMatch':'reasonMatch'):'reasonSeason'),t(a.unexplored?'unexploredWater':'recordedWater'),...(a.latestEvidenceHours!=null?[t('latestHours',{hours:a.latestEvidenceHours})]:[]),...(a.travelFromMinutes!=null?[t('fromHere',{minutes:a.travelFromMinutes})]:[]),t('travelEstimate',{hours:a.travelHours.toFixed(1),depth:a.depthM})];const out=[];if(a.encounterProxyVessels)out.push(t('proxyReason',{count:a.encounterProxyVessels}));if(a.reviewedTourVessels-a.encounterProxyVessels>0)out.push(t('reviewedReason',{count:a.reviewedTourVessels-a.encounterProxyVessels}));if(a.inferredTourVessels)out.push(t('inferredReason',{count:a.inferredTourVessels}));if(a.fishingVessels)out.push(t('fishingReason',{count:a.fishingVessels}));if(a.whaleReports)out.push(t('whaleReason',{count:a.whaleReports}));if(a.herringReports)out.push(t('herringReason',{count:a.herringReports}));if(a.modelScore!=null)out.push(t(a.kind==='model habitat'?'modelOnlyReason':'modelContextReason',{count:a.priorEncounters14d||0}));return out}
function areaTime(a){if(a.kind==='research habitat')return t('searchComputed',{time:norwayTime(a.modelGeneratedAt)});return a.ageHours==null?t('modelUpdated',{time:norwayTime(a.modelGeneratedAt)}):t('latestHours',{hours:a.ageHours})}
function visibleAreas(){const areas=state.analysis.searchAreas||[];const filtered=state.areasOnly?areas.filter(a=>a.kind==='research habitat'||(a.modelScore!=null&&!a.unscored&&a.kind!=='fishing activity')):areas;return state.bestOnly?filtered.filter(a=>a.kind!=='fishing activity').slice(0,3):filtered}
function confidenceText(a){if(a.kind==='research habitat')return t(a.reason==='recent activity'?'researchConfidence':'explorationConfidence');const c=a.confidence;if(!c)return t('confidenceLimited');return t(c.samples>=40?'confidenceModerate':'confidenceLimited')+' · '+t('testedRange',{low:c.low,high:c.high,count:c.samples})}
function bestAreas(){return [...(state.analysis.searchAreas||[])].filter(a=>a.kind!=='fishing activity').sort((a,b)=>b.score-a.score).slice(0,3)}
function paintSearchAreas(){
 if(!state.map)return;
 state.map.setHeatmap(state.analysis.heatmap||null,state.bestOnly,state.heatMode);
 renderHeatLegend();
 state.map.setData('priority',[]);
 state.map.setVisible('heatmap',$('showPriority').checked||state.areasOnly);
}
function renderHeatLegend(){
 const map=state.map,stats=map?.heatStats,tour=state.heatMode==='tour';
 $('heatLegendTitle').textContent=t(tour?(map?.heatLocal?'bestInView':'bestInRegion'):'fixedLegend');
 $('heatLegendTicks').innerHTML=(tour?[t('lower'),t('stronger'),t('bestRelative')]:['0','25','50','75','100']).map(x=>'<span>'+x+'</span>').join('');
 $('heatLegendDetail').textContent=stats?.flat?t('scoresSimilar'):tour?t(stats?.close?'scoresClose':'tourLegendNote'):t('fixedLegendNote');
}
function relativeEvidence(cell){
 if(state.heatMode!=='tour')return '';
 const stats=state.map?.heatStats;
 if(!stats)return '';
 const rank=t(stats.flat?'scoresSimilar':'relativeRank',{percent:stats.strongerThan(cell[2])});
 return '<p class="evidence-rank">'+rank+'</p><p class="info">'+t('viewScoreRange',{low:stats.min.toFixed(1),high:stats.max.toFixed(1)})+' '+t(stats.close?'scoresClose':'tourLegendNote')+'</p>';
}
function renderPriority(){paintSearchAreas()}
let evidencePoint=null;
function showEvidence(coord,cell){
 evidencePoint=coord;const heat=state.analysis.heatmap;
 const keys=['evSeabed','evEnvironment','evSeason','evPast','evBoats','evReports','evSeaState','evCatch'];
 const notes=['evSeabedNote','evEnvironmentNote','evSeasonNote','evPastNote','evBoatsNote','evReportsNote','evSeaStateNote','evCatchNote'];
 const max=[30,35,10,5,10,45,6,20],columns=[3,4,5,6,7,8,9,19];
 const catchInfo=heat.herringSummary;
 const catchNote=catchInfo?'<p class="info">'+(heat.regional?t('regionalCatchNote'):t(catchInfo.localReports?'catchCoverage':catchInfo.outsideReportsUsed?'outsideCatches':'noLocalCatches',{count:catchInfo.localReports||catchInfo.outsideReportsUsed}))+' '+t('catchMovementLimit')+((cell[22]||0)>0?' '+t('incomingCatch',{points:cell[22].toFixed(1)}):'')+'</p><p class="info">'+t('catchUpdated',{time:catchInfo.retrievedAt?norwayTime(catchInfo.retrievedAt):t('unknown')})+' · <a href="https://www.sildelaget.no/no/kart/" target="_blank" rel="noopener noreferrer">Norges Sildesalgslag</a></p>':'';
  const rows=keys.map((k,i)=>({key:k,note:notes[i],value:cell[columns[i]]||0,max:max[i],index:i}));
  const top=rows.filter(r=>r.value>0).sort((a,b)=>b.value-a.value).slice(0,3);
  const gauge=r=>'<div class="evidence-label"><span>'+t(r.key)+'</span><b>'+(r.value>0?'+':'')+r.value.toFixed(1)+'</b></div><meter min="0" max="'+r.max+'" value="'+Math.abs(r.value)+'" aria-label="'+t(r.key)+'"></meter>';
  const stats=state.map?.heatStats;
  const rank=state.heatMode==='tour'&&stats?'<p class="evidence-rank">'+t(stats.flat?'scoresSimilar':'relativeRank',{percent:stats.strongerThan(cell[2])})+'</p>':'';
  const data=(heat.regional?'<p class="info">'+t('regionModelNote')+'</p>':'')+'<p class="info">'+t('independentBoats',{count:cell[10]})+'</p><p class="info">'+t(cell[12]===1?'estimatedWaves':cell[12]===0?'modelWaves':'missingWaves')+'</p>'+
   (cell[13]!=null?'<div class="evidence-facts"><div>'+cell[13]+' m<span>'+t('waveHeightEvidence')+'</span></div><div>'+cell[14]+' s<span>'+t('wavePeriodEvidence')+'</span></div><div>'+cell[15]+' m/s<span>'+t('waveSpeedEvidence')+'</span></div></div>':'')+
   '<p class="info">'+t(cell[16]===1?'estimatedOcean':cell[16]===0?'modelOcean':'missingOcean',{km:cell[17]??''})+'</p>'+
   (heat.modelVersion?'<p class="info">'+t('forecastDetail',{metres:heat.environmentSummary?.sampleSpacingM??800,count:cell[18]??0,total:heat.environmentInputCount??0})+'</p>':'')+catchNote+
   '<p class="info">'+escapeHtml(norwayTime(heat.forecastAt))+'<br>'+coord.lat.toFixed(4)+'° N, '+coord.lon.toFixed(4)+'° E</p><p class="info">'+t('evidenceLimit')+'</p>';
  $('evidenceBody').innerHTML='<div class="evidence-total"><span>'+t('searchIndex')+'</span><strong>'+cell[2].toFixed(1)+'<small>/100</small></strong></div>'+rank+
   '<p class="evidence-time">'+escapeHtml(shortNorwayTime(heat.forecastAt))+' · '+t('norwayTimeLabel')+'</p><h3 class="evidence-heading">'+t('mainReasons')+'</h3>'+
   (top.length?top.map(r=>'<div class="top-reason">'+gauge(r)+'</div>').join(''):'<p class="info">'+t('littleEvidence')+'</p>')+
   '<details class="evidence-more"><summary>'+t('allFactors')+'</summary>'+rows.map(r=>'<details class="evidence-row '+(r.value<0?'negative':'')+'"><summary>'+gauge(r)+'</summary><small>'+t(r.note)+(r.index===1&&!heat.environmentExamples?' '+t('noEnvironmentalAnalogs'):'')+'</small></details>').join('')+'</details>'+
   '<details class="evidence-more"><summary>'+t('dataBehindScore')+'</summary>'+data+'</details><p class="evidence-limit">'+t('legendLimit')+'</p>';

 if(!$('evidenceDialog').open)$('evidenceDialog').showModal();
}
function renderSignals(){
 const current=state.analysis.zones;
 state.zones=current;
 paintZones(current);
 const shown=$('showRecent').checked;
 $('zoneMetric').textContent=shown?current.length:0;
 $('eventMetric').textContent=state.analysis.events.length;
 const selected=shown?[...current].sort((a,b)=>(b.stale?0:1000)+b.score-(a.stale?0:1000)-a.score):[];
 const items=selected.slice(0,8);
 $('signalList').innerHTML=items.length?items.map(z=>'<div class="signal" tabindex="0" role="button" data-zone="'+state.zones.indexOf(z)+'"><div class="signal-head"><strong>'+t('recentZone')+' · '+t(z.vessels===1?'vesselOne':'vesselMany',{count:z.vessels})+'</strong><span class="score '+z.level+'">'+t('level'+z.level[0].toUpperCase()+z.level.slice(1))+' · '+z.score+'</span></div><small>'+t('slowSegments',{count:z.events.length})+' · '+t('last')+' '+escapeHtml(z.lastDay)+' · '+t(z.stale?'stale':'recent')+'<br>'+z.lat.toFixed(3)+'° N, '+z.lon.toFixed(3)+'° E</small></div>').join(''):'<div class="empty">'+t('noZones')+'</div>';
 $('signalList').querySelectorAll('[data-zone]').forEach(node=>{let z=state.zones[+node.dataset.zone];node.onclick=()=>{state.map?.setView([z.lat,z.lon],11)};node.onkeydown=ev=>{if(ev.key==='Enter'||ev.key===' '){ev.preventDefault();node.click()}}});
 renderLayers();
}
function render(){if(!state.base)return;
 $('savedReportCount').textContent=t('savedReportCount',{count:whaleReports().length});$('fleetMetric').textContent=visibleVessels().length;$('fleetNames').textContent=Object.values(state.base.fleet).map(x=>x.name).join(' · ');
 if(state.map){paintVessels();paintSightings();renderPriority();renderSignals();}
}
let analysisBusy=false,forecastTimer,heatError=false,heatPreview=false,forecastJob=null,forecastSequence=0,forecastKey='',forecastUnreachable=false,lastAppliedForecastId='',forecastJobReceived=Date.now();
function heatStatus(){
 const heat=state.analysis.heatmap,hidden=!$('showPriority').checked&&!state.areasOnly,job=forecastJob;
 const changed=heatPreview||(heat&&forecastKey!==analysisQuery());
 const since=(Date.now()-forecastJobReceived)/1000;
 const progressAge=(job?.progressAgeSeconds||0)+since;
 const long=analysisBusy&&progressAge>45;
 const stage=job?.stage||'queued';
 const count=job?.total>0?' · '+Math.round(100*job.done/job.total)+'%':'';
 let status=heatError?t(forecastUnreachable?'predictionUnreachable':'predictionFailed'):analysisBusy?t('stage_'+stage)+count:state.map?.heatPainting?t('stage_drawing'):heatPreview?t('predictionSaved'):heat?t(heat.coverage?.state==='unavailable'?(heat.coverage.zoomRequired?'regionZoom':'regionUnavailable'):heat.coverage?.state==='limited'?'regionLimited':'predictionReady'):t('stage_queued');
 if(forecastUnreachable&&analysisBusy)status=t('predictionChecking');
 if(long&&!forecastUnreachable)status=t('predictionSlow')+' · '+t('stage_'+stage)+count;
 $('searchUpdateStatus').textContent=status;
 $('forecastStatusButton').dataset.status=heatError?'error':analysisBusy||state.map?.heatPainting?'working':'ready';
 let detail=analysisBusy?t('predictionElapsed',{seconds:Math.round(job?.elapsedSeconds||0)}):heat?.generatedAt?t('predictionUpdated',{time:norwayTime(heat.generatedAt)}):t('predictionDetails');
 if(heat&&(heatPreview||changed||heatError||analysisBusy))detail=t('predictionShowing',{time:norwayTime(heat.forecastAt)});
 $('forecastStatusDetail').textContent=detail;
 $('heatProgress').hidden=hidden||!!heat;
 document.querySelector('.heat-legend').hidden=hidden||!heat?.cells?.length;
 $('heatProgressText').textContent=hidden?t('heatHidden'):status;
 $('retryHeat').hidden=!heatError&&!hidden&&!long;
 $('retryHeat').textContent=t(hidden?'showHeat':'retryHeat');
 $('restartForecast').hidden=!heatError&&!long;
 if($('forecastStatusDialog').open)renderForecastStatus();
}
function renderForecastStatus(){
 const h=state.analysis.heatmap,j=forecastJob,env=h?.environmentSummary,rows=[
  [t('forecastLabel'),$('searchUpdateStatus').textContent],
  [t('predictionRuntime'),t('predictionElapsed',{seconds:Math.round((j?.elapsedSeconds||0)+(analysisBusy?(Date.now()-forecastJobReceived)/1000:0))})],
  [t('predictionProgressAge'),j?.state==='ready'?t('predictionComplete'):j?t('secondsAgo',{seconds:Math.round((j.progressAgeSeconds||0)+(Date.now()-forecastJobReceived)/1000)}):'—'],
  [t('predictionMapTime'),h?norwayTime(h.forecastAt):t('stage_queued')],
  [t('predictionBuilt'),h?.generatedAt?norwayTime(h.generatedAt):t('predictionSaved')],
  [t('liveBoats'),$('dataStatus').textContent],
  [t('predictionOcean'),env?.physicalAvailable?t('predictionOceanReady',{time:env.physicalUpdated?norwayTime(env.physicalUpdated):'—'}):t('predictionOceanMissing')],
  [t('gfwLayer'),h?.fishingSummary?.retrievedAt?t('gfwLoaded',{time:norwayTime(h.fishingSummary.dataThrough)}):t('gfwWaiting')]
 ];
  const showRows=items=>'<dl class="update-details">'+items.map(([k,v])=>'<div><dt>'+escapeHtml(k)+'</dt><dd>'+escapeHtml(v)+'</dd></div>').join('')+'</dl>';
  const body=$('forecastStatusBody'),expanded=body.querySelector('.calculation-details')?.open,focused=document.activeElement?.closest('.calculation-details')!==null&&body.contains(document.activeElement),scroll=$('forecastStatusDialog').scrollTop;
  if(h?.coverage)rows.push([t('regionCoverage'),h.coverage.state==='unavailable'?t(h.coverage.zoomRequired?'regionZoom':'regionUnavailable'):t('regionCoverageNote',{percent:Math.round((h.coverage.oceanFraction||0)*100),metres:h.scoreCellMetres})]);
  body.innerHTML='<p class="update-state">'+escapeHtml(rows[0][1])+'</p>'+showRows([rows[3],rows[5],rows[6],rows[7],...(rows[8]?[rows[8]]:[])])+
    '<details class="calculation-details"'+(expanded?' open':'')+'><summary>'+t('calculationDetails')+'</summary>'+showRows([rows[1],rows[2],rows[4]])+'<p class="info">'+t('predictionIndependent')+'</p></details><p class="info">'+t('predictionMeaning')+'</p>';
  if(focused)body.querySelector('.calculation-details>summary').focus({preventScroll:true});$('forecastStatusDialog').scrollTop=scroll;

}
let forecastRegion=null,viewportForecastTimer=null,regionZoom=null;
function viewedBounds(){
 const m=state.map;if(!m||!m.width||!m.height)return null;
 const points=[[0,0],[m.width,0],[m.width,m.height],[0,m.height]].map(([x,y])=>m.toGeo(x,y));
 return [Math.max(-180,Math.min(...points.map(p=>p.lon))),Math.max(-85,Math.min(...points.map(p=>p.lat))),Math.min(180,Math.max(...points.map(p=>p.lon))),Math.min(85,Math.max(...points.map(p=>p.lat)))];
}
function updateForecastRegion(){
 const b=viewedBounds();if(!b)return false;
 if(forecastRegion&&Math.abs(state.map.zoom-regionZoom)<1&&b[0]>=forecastRegion[0]&&b[1]>=forecastRegion[1]&&b[2]<=forecastRegion[2]&&b[3]<=forecastRegion[3])return false;
 const lat=(b[1]+b[3])/2,dy=Math.max(.18,(b[3]-b[1])*.3),dx=Math.max(.18/Math.max(.1,Math.cos(lat*Math.PI/180)),(b[2]-b[0])*.3);
 forecastRegion=[Math.max(-180,Math.floor((b[0]-dx)*10)/10),Math.max(-85,Math.floor((b[1]-dy)*10)/10),Math.min(180,Math.ceil((b[2]+dx)*10)/10),Math.min(85,Math.ceil((b[3]+dy)*10)/10)];
 regionZoom=state.map.zoom;return true;
}
function scheduleViewportForecast(){
 clearTimeout(viewportForecastTimer);
 viewportForecastTimer=setTimeout(()=>{
  try{localStorage.setItem('whalespotter-map-view',JSON.stringify({center:state.map.center,zoom:state.map.zoom}))}catch{}
  if(state.base&&updateForecastRegion())analyze();
 },750);
}
function analysisQuery(){
 if(!forecastRegion)updateForecastRegion();
 return '/api/forecast?window='+encodeURIComponent($('window').value)+'&species='+encodeURIComponent($('whaleSpecies').value)+'&horizon='+encodeURIComponent($('oceanHour').value)+(forecastRegion?'&bounds='+forecastRegion.join(','):'');
}
async function forecastApi(url,timeoutMs=12000){
 const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),timeoutMs);
 try{return await api(url,{signal:controller.signal})}finally{clearTimeout(timer)}
}
async function analyze(retry=false){
 const query=analysisQuery();
 if(analysisBusy&&query===forecastKey&&retry!==true)return;
 const sequence=++forecastSequence;forecastKey=query;analysisBusy=true;heatError=false;forecastUnreachable=false;forecastJob=null;heatStatus();
 try{
  let job=await forecastApi(query+(retry===true?'&retry=1':'')),failures=0;
  while(sequence===forecastSequence){
   forecastJob=job;forecastJobReceived=Date.now();heatStatus();
   if(job.state==='error')throw Error('calculation');
   if(job.state==='superseded')throw Error('superseded');
   if(job.state==='ready'){
    if(lastAppliedForecastId===job.id)return state.analysis;
    const response=await forecastApi('/api/forecast?id='+encodeURIComponent(job.id)+'&result=1',60000);
    if(sequence!==forecastSequence||query!==analysisQuery())return;
    const result=response.result;
    if(!result?.heatmap||(!result.heatmap.cells?.length&&result.heatmap.coverage?.state!=='unavailable'))throw Error('calculation');
    state.analysis=result;lastAppliedForecastId=job.id;heatPreview=false;render();
    $('oceanWhen').textContent=shortNorwayTime(result.heatmap.forecastAt);
    return result;
   }
   await new Promise(resolve=>setTimeout(resolve,document.hidden?5000:1000));
   if(sequence!==forecastSequence)return;
   try{job=await forecastApi('/api/forecast?id='+encodeURIComponent(job.id));failures=0;forecastUnreachable=false}
   catch(e){forecastUnreachable=true;if(++failures>=3)throw e;job={...job,progressAgeSeconds:(job.progressAgeSeconds||0)+12};heatStatus()}
  }
 }catch(e){
  if(sequence!==forecastSequence)return;
  heatError=true;forecastUnreachable=e.message!=='calculation'&&e.message!=='superseded';
 }finally{
  if(sequence===forecastSequence){analysisBusy=false;heatStatus()}
 }
}
let fishingData=null,fishingLoadAt=0,fishingBusy=false;
function renderFishing(){
 const status=fishingData?.status||state.base?.fishingSettings||{};
 const connected=status.configured&&status.useAllowed;
 const message=t(!connected?'gfwNotConnected':status.status==='check access'?'gfwCheckAccess':!status.retrievedAt?'gfwWaiting':'gfwLoaded',{time:status.dataThrough?norwayTime(status.dataThrough):t('unknown')});
 note('gfwSettingsStatus',message);$('gfwLayerStatus').textContent=message;
 $('disconnectGfw').hidden=!status.configured;
 if(!state.map)return;
 const grouped=new Map();
 for(const r of fishingData?.cells||[]){const key=r.lat+','+r.lon;let cell=grouped.get(key);if(!cell){cell={lat:r.lat,lon:r.lon,hours:0,first:r.date,last:r.date};grouped.set(key,cell)}cell.hours+=r.hours;cell.first=cell.first<r.date?cell.first:r.date;cell.last=cell.last>r.date?cell.last:r.date;}
 state.map.setData('gfw',[...grouped.values()].map(r=>({id:'gfw-'+r.lat+'-'+r.lon,type:'grid',lat:r.lat,lon:r.lon,step:.01,
  popup:'<div class="pophead">Global Fishing Watch</div><p>'+t('gfwHours',{hours:r.hours.toFixed(1)})+'</p><p>'+escapeHtml(r.first)+' – '+escapeHtml(r.last)+'</p><p>'+t('gfwEvidence')+'</p><a href="https://globalfishingwatch.org" target="_blank" rel="noopener noreferrer">Powered by Global Fishing Watch</a>'})));
}
async function loadFishing(){
 if(fishingBusy||Date.now()-fishingLoadAt<600000)return;
 fishingBusy=true;
 try{fishingData=await api('/api/fishing-activity');fishingLoadAt=Date.now();renderFishing()}catch(e){note('gfwSettingsStatus',t('gfwLoadFailed'),true)}finally{fishingBusy=false}
}
async function saveFishing(ev,disconnect=false){
 ev?.preventDefault();const button=$('saveGfwSettings');button.disabled=true;
 try{state.base.fishingSettings=await api('/api/fishing-settings',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(disconnect?{disconnect:true}:{token:$('gfwToken').value,useAllowed:$('gfwAllowed').checked})});$('gfwToken').value='';fishingData=null;fishingLoadAt=0;renderFishing();loadFishing()}
 catch(e){note('gfwSettingsStatus',t('gfwSaveFailed'),true)}finally{button.disabled=false}
}

function renderAisSettings(){
 const mode=state.base?.aisSettings?.mode||'public';$('aisProvider').value=mode;toggleAisCredentials();
 note('aisSettingsStatus',t(mode==='barentswatch'?'aisConfigured':'aisUsingPublic'));
}
function toggleAisCredentials(){
 const enabled=$('aisProvider').value==='barentswatch';$('aisCredentials').hidden=!enabled;
 $('aisClientId').required=enabled;$('aisClientSecret').required=enabled;
}
async function saveAisSettings(ev){
 ev.preventDefault();const button=$('saveAisSettings');button.disabled=true;
 try{
  state.base.aisSettings=await api('/api/ais-settings',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({mode:$('aisProvider').value,clientId:$('aisClientId').value,clientSecret:$('aisClientSecret').value})});
  $('aisClientId').value='';$('aisClientSecret').value='';renderAisSettings();liveNext=0;liveFailures=0;if(liveBusy)liveRefreshQueued=true;else await refresh(false);
 }catch(e){note('aisSettingsStatus',t('aisSaveFailed'),true)}finally{button.disabled=false;}
}
function renderLiveStatus(){
 if(!state.live)return;
 const live=state.live,vessels=visibleVessels(),ages=vessels.map(ageMinutes),minAge=ages.length?Math.min(...ages):null;
 const unavailable=live.offline||state.feedError,fresh=vessels.filter(v=>window.WhaleLive.isRecent(v,!unavailable)).length,old=vessels.length-fresh;
 $('lastUpdated').textContent=live.captured?t('aisChecked',{time:norwayTime(live.captured),age:minAge===null?t('ageUnknown'):t('minutesOld',{minutes:minAge})}):t('savedAis');
 $('mobileFreshness').textContent=$('lastUpdated').textContent;
 const stream=live.stream,bounds=live.coverage?.streamBounds,center=state.map?.center;
 const inStream=!bounds||!center||center[0]>=bounds.south&&center[0]<=bounds.north&&center[1]>=bounds.west&&center[1]<=bounds.east;
 const connected=stream?.connected&&inStream,loading=stream&&typeof stream.snapshotCount==='number'&&!stream.snapshotAt;
 $('liveBoats').querySelector('[data-i18n]').textContent=t('liveBoats');
 const view=window.WhaleLive.summarize(vessels,!unavailable,v=>{if(!state.map)return true;const p=state.map.toScreen(v.lat,v.lon);return p.x>=0&&p.y>=0&&p.x<=state.map.width&&p.y<=state.map.height});
 const mode=stream?.state==='offline'?'aisOffline':connected?'aisStreaming':live.coverage?.snapshotScope==='norway-open-ais'&&!inStream?'aisSnapshot':stream?.state==='reconnecting'?'aisReconnecting':stream?.state==='connecting'?'aisConnecting':stream?.state==='public'?'aisSnapshot':'aisSaved';
 $('liveConnection').textContent=!$('showWhale').checked?t('boatsHidden'):loading&&mode!=='aisOffline'?t('aisLoadingBoats'):connected?t('boatsInViewShort',{count:view.total}):t(mode);
 $('liveBoats').setAttribute('aria-label',t('boatsToggleLabel',{count:view.total}));
 $('liveConnection').title=t('aisViewHelp')+(loading?' '+t('aisSnapshotPending'):'');
 $('liveConnection').className=connected?'connected':'';
 $('dataStatus').textContent=t(mode)+' · '+t('boatCounts',{fresh,old})+(mode==='aisSnapshot'?' · '+t('snapshotCadence',{minutes:Math.round((live.coverage?.snapshotIntervalSeconds||180)/60)}):'');
 $('dataStatus').className='badge '+(fresh?'live':'historical');
 $('fleetMetric').textContent=vessels.length;
 $('feedHealth').textContent=(unavailable?t('savedAis'):t('feedHealth',{source:live.source||'AIS',count:vessels.length,added:live.added})+(live.fallbackError?t('fallback'):''))+' '+t('boatAgeKey')+(loading?' '+t('aisSnapshotPending'):'')+(stream?.error?' '+t('aisStreamError',{error:stream.error,seconds:stream.retryInSeconds}):'');
}

function renderOcean(){
 const forecast=state.ocean;
 const offset=Number($('oceanHour').value);
 $('oceanOffset').textContent=offset===0?t('now'):t('hoursAhead',{hours:offset});
 const desired=Date.now()+offset*3600000;
 $('oceanWhen').textContent=shortNorwayTime(new Date(desired).toISOString());
 $('forecastEarlier').disabled=offset===0;$('forecastLater').disabled=offset===24;
 $('oceanWhen').title=norwayTime(new Date(desired).toISOString());
 $('oceanHour').setAttribute('aria-valuetext',t('sliderTime',{hours:offset,time:norwayTime(new Date(desired).toISOString())}));
 if(!forecast)return;
 const rows=forecast.hours||[];
 const row=rows.reduce((best,item)=>!best||Math.abs(Date.parse(item.time)-desired)<Math.abs(Date.parse(best.time)-desired)?item:best,null);
 const number=(v,digits)=>Number.isFinite(v)?v.toFixed(digits):'—';
 $('oceanWave').textContent=number(row?.waveHeightM,1);
 $('oceanCurrent').textContent=number(row?.currentSpeedMs,2);
 $('oceanTemp').textContent=number(row?.waterTempC,1);
 $('oceanStatus').textContent=t('oceanMeta',{distance:forecast.modelDistanceKm,time:norwayTime(forecast.updatedAt),stale:forecast.stale?t('oceanStale'):''});
}
function renderOceanLocation(){const p=state.oceanPoint;if(!p)return;const label=t('forecastAtPoint',{lat:p.lat.toFixed(3),lon:p.lon.toFixed(3)});$('oceanPlace').textContent=label;state.map?.setData('forecastPoint',[{type:'point',lat:p.lat,lon:p.lon,radius:6,color:'#ffffff',popup:'<div class="pophead">'+escapeHtml(label)+'</div>'}])}
async function loadOcean(){
 $('oceanStatus').textContent=t('oceanLoading');
 const point=state.oceanPoint;if(!point)return;
 const area=`${point.lat.toFixed(3)},${point.lon.toFixed(3)}`;
 state.ocean=state.oceans[area]||null;
 if(state.ocean){renderOcean();return}
 renderOcean();for(const id of ['oceanWave','oceanCurrent','oceanTemp'])$(id).textContent='—';
 try{const forecast=await api('/api/ocean?lat='+encodeURIComponent(point.lat.toFixed(3))+'&lon='+encodeURIComponent(point.lon.toFixed(3)));state.oceans[area]=forecast;if(state.oceanPoint===point){state.ocean=forecast;renderOcean()}}
 catch(e){if(state.oceanPoint!==point)return;$('oceanStatus').textContent=t('oceanUnavailable');renderOcean();for(const id of ['oceanWave','oceanCurrent','oceanTemp'])$(id).textContent='—'}
}
async function warmOcean(){
 await loadOcean();
 try{state.modelStatus=await api('/api/model-status');renderModelStatus()}catch(e){}
}
function renderModelStatus(){
 const status=state.modelStatus;if(!status)return;
 $('modelStatus').textContent=status.validated?
  t('modelReady',{count:status.usable,past:status.historic?.data?.encounterProxies||0}):
  t('modelProgress',{count:status.usable,positive:status.positive,negative:status.negative,past:status.historic?.data?.encounterProxies||0});
}
let liveBusy=false,liveNext=0,liveFailures=0,liveRefreshQueued=false,appForeground=true,lastAutoHeat=Date.now();
async function refresh(updateHeat=false){
 if(liveBusy||Date.now()+40<liveNext||!appForeground)return;
 const requestStarted=Date.now();liveBusy=true;liveNext=requestStarted+1000;
 const b=$('refreshBtn'),announce=!!updateHeat||!state.live;b.disabled=true;if(announce)b.textContent=t('fetching');
 try{const live=await api('/api/live?stream=1&online='+(hasInternet()?'1':'0')+(state.live?.cursor?'&cursor='+encodeURIComponent(state.live.cursor):''));state.live=window.WhaleLive.merge(state.live,live);state.feedError=false;liveFailures=0;liveNext=requestStarted+(live.refreshAfterMs||120000);
 paintVessels();renderLiveStatus();if(updateHeat)analyze();if(announce)note('importStatus',t('savedPositions',{count:live.added}));
 }catch(e){liveFailures++;liveNext=Date.now()+Math.min(900000,2000*2**Math.min(liveFailures,8));state.feedError=true;paintVessels();$('dataStatus').textContent=t('unavailableStatus');$('dataStatus').className='badge historical';
 $('feedHealth').textContent=t('feedUnavailable');
 note('importStatus',t('feedUnavailable'),true)
 }finally{liveBusy=false;b.disabled=false;b.textContent=t('refresh');if(liveRefreshQueued){liveRefreshQueued=false;liveNext=0;refresh(false)}}
}
async function refreshCandidates(){
 try{state.candidates=(await api('/api/candidates')).candidates||[];renderCandidates();}
 catch(e){note('candidateStatus',e.message,true)}
}
function renderCandidates(){
 const list=$('candidateList'), candidates=state.candidates.slice(0,30);
 list.innerHTML=candidates.length?candidates.map(v=>'<div class="signal" data-candidate="'+v.mmsi+'"><div class="signal-head"><strong>'+escapeHtml(v.name)+'</strong><span class="score medium">'+t(v.candidateScore>=50?'likelyTour':'review')+' '+v.candidateScore+'/80</span></div><small>MMSI '+v.mmsi+' · '+t('aisPoints',{count:v.samples})+'<br>'+escapeHtml(candidateReasons(v))+'<br>'+t('last')+' '+norwayTime(v.ts,true)+'</small><div style="display:flex;gap:6px;margin-top:9px"><button class="button" data-approve="'+v.mmsi+'">'+t('confirmTour')+'</button><button class="button ghost" data-reject="'+v.mmsi+'">'+t('exclude')+'</button><button class="button ghost" data-inspect="'+v.mmsi+'">'+t('track')+'</button></div></div>').join(''):'<div class="empty">'+t('noCandidates')+'</div>';
 list.querySelectorAll('[data-approve]').forEach(b=>b.onclick=()=>reviewCandidate(+b.dataset.approve,'approve'));
 list.querySelectorAll('[data-reject]').forEach(b=>b.onclick=()=>reviewCandidate(+b.dataset.reject,'reject'));
 list.querySelectorAll('[data-inspect]').forEach(b=>b.onclick=()=>{const v=state.candidates.find(x=>x.mmsi===+b.dataset.inspect);if(v)drawTrack(v)});
}
function candidateReasons(v){
 if(window.WSLanguage.get()==='en')return v.reasons.join(' · ');
 const dictionary={'Passenger or leisure AIS category':'AIS-type for passasjer- eller fritidsbåt','Tour-compatible vessel length':'Båtlengde som passer for tur','Operating in the Skjervøy search region':'Seiler i Skjervøy-området','Low speed away from primary harbours':'Lav fart utenfor havn','Repeated AIS observations collected':'Flere AIS-posisjoner lagret','Name contains tourism-related terms':'Navnet har ord knyttet til turisme'};
 return v.reasons.map(reason=>dictionary[reason]||'AIS-grunnlag må kontrolleres').join(' · ');
}
async function reviewCandidate(mmsi,mode){
 const v=state.candidates.find(x=>x.mmsi===mmsi);if(!v)return;
 if(mode==='approve'&&!confirm(t('verifyBoat',{name:v.name})))return;
 try{if(mode==='approve'){const result=await api('/api/fleet',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({mmsi,name:v.name})});state.base.fleet=result.fleet;}
 else await api('/api/exclude',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({mmsi})});
 note('candidateStatus',t(mode==='approve'?'approved':'excluded',{name:v.name}));
 await analyze();
 }catch(e){note('candidateStatus',e.message,true)}
}
function renderResearch(){if(!state.base?.research)return;
 const data=state.base.research;
 $('researchList').innerHTML=data.items.map(it=>{const copy=window.WSLanguage.get()==='no'?window.WSLanguage.researchNo[it.id]:null;return '<article class="research"><strong>'+escapeHtml(copy?.[0]||it.title)+'</strong><small>'+escapeHtml(it.source)+' · '+t('published')+' '+escapeHtml(it.published)+'</small><p>'+escapeHtml(copy?.[1]||it.finding)+'</p><p style="color:#d7bb83">'+escapeHtml(copy?.[2]||it.operational_use)+'</p><a target="_blank" rel="noopener noreferrer" href="'+escapeHtml(it.url)+'">'+t('readSource')+' ↗</a></article>'}).join('');
 $('sourceLinks').innerHTML=data.links.map(it=>'<article class="research"><a target="_blank" rel="noopener noreferrer" href="'+escapeHtml(it.url)+'">'+escapeHtml(sourceTitle(it))+' ↗</a><p>'+escapeHtml(sourceNote(it))+'</p></article>').join('');
}

function sourceTitle(it){if(window.WSLanguage.get()==='en')return it.title;return ({'Norges Sildesalgslag — recent NSSH catch map':'Norges Sildesalgslag — fangstkart','Fiskeridirektoratet — daily updated fishing VMS':'Fiskeridirektoratet — VMS for fiskebåter','BarentsWatch NAIS — AIS vessel comparison':'BarentsWatch NAIS — sammenlign AIS-posisjoner','Kystverket HAIS — historic tracks':'Kystverket HAIS — historiske båtspor'})[it.title]||it.title}
function sourceNote(it){if(window.WSLanguage.get()==='en')return it.note;return ({'Norges Sildesalgslag — recent NSSH catch map':'Viser fangstrapporter. Fangststedet er ikke nødvendigvis der stimen er nå.','Fiskeridirektoratet — daily updated fishing VMS':'Offentlige posisjoner for fiskebåter. VMS viser ikke fiskeslag.','BarentsWatch NAIS — AIS vessel comparison':'Offisiell kontroll av båtposisjoner. Tilgjengelig sporhistorikk varierer.','Kystverket HAIS — historic tracks':'Last ned gamle båtposisjoner fra en offisiell kilde.'})[it.title]||it.note}

async function upload(){const file=$('file').files?.[0];if(!file)return;note('importStatus',t('importing',{name:file.name}));try{const d=await api('/api/import',{method:'POST',headers:{'X-Filename':file.name},body:file});note('importStatus',t('imported',{added:d.added,parsed:d.parsed}));await analyze()}catch(e){note('importStatus',e.message,true)}finally{$('file').value=''}}
function download(){if(window.WhaleSpotterAndroid)return;const payload={generated:new Date().toISOString(),note:'AIS encounter proxies are inferred animal activity, not witnessed sightings',current:state.analysis,prey:state.base.prey,sightings:state.base.sightings};const body=JSON.stringify(payload,null,2);const blob=new Blob([body],{type:'application/json'});const url=URL.createObjectURL(blob);const a=document.createElement('a');a.href=url;a.download='whalespotter-evidence.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),3000)}
function switchLanguage(){window.WSLanguage.set($('language').value);renderAisSettings();renderFishing();renderResearch();render();renderCandidates();renderLiveStatus();renderOceanLocation();renderOcean();renderModelStatus();for(const id of ['importStatus','fleetStatus','candidateStatus'])note(id,'');if(state.feedError){$('dataStatus').textContent=t('unavailableStatus');$('feedHealth').textContent=t('feedUnavailable')};if(state.reportCoord){$('reportTitle').textContent=state.reportKind==='herring'?(window.WSLanguage.get()==='no'?'Rapporter sild':'Report herring'):(window.WSLanguage.get()==='no'?'Rapporter hval':'Report whale');$('reportPlace').textContent=t('reportAt',{lat:state.reportCoord.lat.toFixed(4),lon:state.reportCoord.lon.toFixed(4)})}$('evidenceDialog').close();renderHeatLegend();heatStatus();state.map?.render();setReportMode(state.reporting)}
function setMobileTab(name){
 const layers=name==='layers';$('layerPage').hidden=!layers;document.querySelector('.chart-stage').hidden=layers;$('forecastDock').hidden=layers;
 document.querySelectorAll('[data-mobile-tab]').forEach(b=>b.setAttribute('aria-current',b.dataset.mobileTab===name?'page':'false'));
 if(!layers)requestAnimationFrame(()=>state.map?.resize());
 syncNativeBack();
}
function bind(){
 window.WhaleIcons.apply();
 if(!window.WhaleSpotterAndroid)document.querySelectorAll('[data-desktop-only]').forEach(el=>el.hidden=false);
 $('menuUpdates').onclick=()=>{$('menuDialog').close();renderForecastStatus();$('forecastStatusDialog').showModal()};
 $('openLegend').onclick=()=>{$('legendDialog').showModal()};
 $('cancelPick').onclick=()=>setReportMode(false);
 for(const [id,delta] of [['forecastEarlier',-1],['forecastLater',1]])$(id).onclick=()=>{$('oceanHour').value=Math.max(0,Math.min(24,Number($('oceanHour').value)+delta));$('oceanHour').dispatchEvent(new Event('input'));$('oceanHour').dispatchEvent(new Event('change'))};
 $('heatStyle').value=state.heatMode;$('heatStyle').onchange=()=>{state.heatMode=$('heatStyle').value;try{localStorage.setItem('whaleHeatStyle',state.heatMode)}catch(e){}renderPriority()};
 $('retryHeat').onclick=()=>{$('showPriority').checked=true;renderLayers();analyze(true)};
 $('forecastStatusButton').onclick=()=>{renderForecastStatus();$('forecastStatusDialog').showModal()};
 $('restartForecast').onclick=()=>{analyze(true)};
 $('map').addEventListener('heatpaintend',heatStatus);
 $('openMenu').onclick=()=>{$('evidenceDialog').close();$('menuDialog').showModal()};
 document.querySelectorAll('[data-close]').forEach(b=>b.onclick=()=>$(b.dataset.close).close());
 document.querySelectorAll('dialog').forEach(dialog=>{
  let backdropPointer=null;
  const outside=event=>{const r=dialog.getBoundingClientRect();return event.clientX<r.left||event.clientX>r.right||event.clientY<r.top||event.clientY>r.bottom};
  dialog.addEventListener('pointerdown',event=>{backdropPointer=event.target===dialog&&outside(event)?event.pointerId:null});
  dialog.addEventListener('pointercancel',()=>{backdropPointer=null});
  dialog.addEventListener('close',()=>{backdropPointer=null});
  dialog.addEventListener('click',event=>{
   // A map touch opens the sheet on pointerup. Its following click is not a backdrop tap.
   const dismiss=backdropPointer!==null&&event.target===dialog&&outside(event)&&(!('pointerId' in event)||event.pointerId===backdropPointer);
   backdropPointer=null;if(dismiss)dialog.close();
  });
 });
 $('liveBoats').onclick=()=>{$('showWhale').checked=!$('showWhale').checked;renderLayers()};
 $('reportMain').onclick=()=>{$('logSighting').click()};
 $('reportHere').onclick=()=>{$('evidenceDialog').close();openReport('whale',evidencePoint)};
$('rotateLeft').onclick=()=>state.map?.rotateBy(-30);$('rotateRight').onclick=()=>state.map?.rotateBy(30);$('showRecent').addEventListener('change',renderSignals);
 for(const [quick,target] of [['quickWhale','logSighting'],['quickImport','importBtn'],['quickExport','exportBtn']])$(quick).onclick=()=>{$('menuDialog').close();$(target).click();if(target==='logSighting'||target==='logPrey')window.scrollTo({top:0,behavior:'smooth'})};
 for(const id of ['showPriority','showBathymetry','showWhale','showCandidates','showFishing','showSightings'])$(id).addEventListener('change',renderLayers);
 $('showGfw').onchange=()=>{renderLayers();if($('showGfw').checked)loadFishing()};$('gfwSettingsForm').onsubmit=saveFishing;$('disconnectGfw').onclick=ev=>saveFishing(ev,true);
 $('aisProvider').onchange=toggleAisCredentials;$('aisSettingsForm').onsubmit=saveAisSettings;
 $('language').addEventListener('change',switchLanguage);$('whaleSpecies').onchange=analyze;
 $('oceanHour').addEventListener('input',()=>{renderOcean();$('evidenceDialog').close();state.map.popup.hidden=true;$('searchUpdateStatus').textContent=t('predictionChoose');$('forecastStatusDetail').textContent=state.analysis.heatmap?t('predictionShowing',{time:norwayTime(state.analysis.heatmap.forecastAt)}):t('predictionDetails')});
 $('oceanHour').addEventListener('change',()=>{clearTimeout(forecastTimer);forecastTimer=setTimeout(analyze,100)});
 $('chooseOcean').onclick=()=>{state.map?.stopFollowing();state.choosingOcean=true;state.reporting=false;state.preyReporting=false;document.querySelector('.map-more').open=false;setMobileTab('spots');mapMessage(t('pickForecast'));if(window.matchMedia('(max-width:700px)').matches)window.scrollTo({top:0,behavior:'smooth'})};
 $('areasOnly').onclick=()=>{state.areasOnly=!state.areasOnly;if(state.map)state.map.popup.hidden=true;$('areasOnly').setAttribute('aria-pressed',String(state.areasOnly));renderPriority();renderLayers()};
 $('bestOnly').onclick=()=>{state.bestOnly=!state.bestOnly;$('bestOnly').setAttribute('aria-pressed',String(state.bestOnly));$('bestOnly').setAttribute('aria-checked',String(state.bestOnly));renderPriority();renderLayers()};
 document.querySelectorAll('[data-mobile-tab]').forEach(button=>button.onclick=()=>setMobileTab(button.dataset.mobileTab));
 $('window').addEventListener('change',analyze);$('autoRefresh').onchange=toggleAuto;$('refreshBtn').onclick=refresh;$('importBtn').onclick=()=>$('file').click();$('file').onchange=upload;$('exportBtn').onclick=download;
 $('fleetForm').onsubmit=async ev=>{ev.preventDefault();try{state.base.fleet=(await api('/api/fleet',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({mmsi:$('newMmsi').value,name:$('newName').value})})).fleet;note('fleetStatus',t('boatAdded'));$('fleetForm').reset();await analyze()}catch(e){note('fleetStatus',e.message,true)}};
 $('logSighting').onclick=()=>{state.map?.stopFollowing();if(state.map)state.map.popup.hidden=true;document.querySelector('.map-more').open=false;state.choosingOcean=false;state.preyReporting=false;$('menuDialog').close();setMobileTab('spots');setReportMode(!state.reporting);$('logSighting').classList.toggle('active',state.reporting)};
 $('cancelReport').onclick=()=>{$('reportDialog').close();state.reportCoord=null;state.reportKind=null;state.reportId=null};
 $('reportDialog').addEventListener('close',()=>{if(!$('reportDialog').open){state.reportCoord=null;state.reportKind=null;state.reportId=null}});
 $('reportForm').onsubmit=async ev=>{
  ev.preventDefault();if(!state.reportCoord||$('saveReport').disabled)return;
  const kind=state.reportKind,coord=state.reportCoord,id=state.reportId;
  const body={lat:coord.lat,lon:coord.lon,note:$('reportNote').value,requestId:id};if(kind==='whale')body.species=$('reportSpecies').value;
  const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),15000);
  setReportSaving(true);$('reportError').hidden=true;
  try{
   const result=await api(kind==='whale'?'/api/sighting':'/api/prey',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),signal:controller.signal});
   const report=result[kind==='whale'?'sighting':'prey'];if(!report||report.requestId!==id)throw Error('Unconfirmed report');
   if(kind==='whale'){
    savedWhaleReports.set(reportKey(report),report);paintSightings();
    $('savedReportCount').textContent=t('savedReportCount',{count:whaleReports().length});
   }else if(state.base){state.base.prey=[...(state.base.prey||[]).filter(s=>reportKey(s)!==reportKey(report)),report]}
   if(state.reportId===id)$('reportDialog').close();
   mapMessage(t('reportStatus'));try{window.WhaleSpotterAndroid?.hapticTap?.()}catch{}
   if(state.base)analyze(true);
  }catch(e){
   if(state.reportId===id&&$('reportDialog').open){$('reportError').textContent=t('reportSaveUnconfirmed');$('reportError').hidden=false;$('reportError').scrollIntoView({block:'nearest'})}
  }finally{clearTimeout(timer);if(state.reportId===id)setReportSaving(false)}
 };
}
function toggleAuto(){
 if(state.autoTimer){clearInterval(state.autoTimer);state.autoTimer=null}
 if($('autoRefresh').checked)state.autoTimer=setInterval(()=>{if(!document.hidden&&appForeground){refresh(false);if(Date.now()-lastAutoHeat>=120000){lastAutoHeat=Date.now();analyze()}}},1000);
}
document.addEventListener('visibilitychange',()=>{if(!document.hidden&&$('autoRefresh').checked){liveNext=0;refresh(false)}});
document.addEventListener('whaleappvisibility',e=>{appForeground=e.detail!==false;if(appForeground&&$('autoRefresh').checked){liveNext=0;refresh(false)}});
window.addEventListener('offline',()=>{liveNext=0;refresh(false)});
window.addEventListener('online',()=>{state.map?.tiles.retry();if($('autoRefresh').checked){liveNext=0;refresh(false)}});
async function loadHeatPreview(){
 try{
  const saved=await api('/api/heatmap-preview');
  if(saved.heatmap?.cells?.length&&!state.analysis.heatmap){
   state.analysis.heatmap=saved.heatmap;heatPreview=true;renderPriority();heatStatus();
   $('oceanWhen').textContent=shortNorwayTime(saved.heatmap.forecastAt);
  }
 }catch(e){}
}
async function boot(){
 window.WSLanguage.apply();bind();makeMap();setMobileTab('spots');renderOcean();toggleAuto();
 try{state.base=await api('/api/bootstrap');state.live=state.base.live||null;renderAisSettings();renderFishing();loadFishing();paintVessels();paintSightings();renderLayers();renderResearch();render();
 renderLiveStatus();
 refresh(false);setInterval(()=>{if(!document.hidden&&$('showGfw').checked)loadFishing()},600000);await loadHeatPreview();analyze();
 }catch(e){heatError=true;heatStatus();mapMessage(t('serverUnavailable'),true)}
}

setInterval(()=>{if(!document.hidden){paintVessels();renderLiveStatus();heatStatus()}},60000);
setInterval(()=>{if(!document.hidden&&analysisBusy)heatStatus()},1000);
boot();
})();
