// New Year's Eve on the Toothbrush page: a countdown kept by Ghost Server's clock, then fireworks and Auld Lang Syne.
window.PARTY=ctx=>{
const {$,ask,show,sound,leave,calm,burst}=ctx,{PI,sin,cos,max,min,floor,ceil,random}=Math;
const css=document.createElement('style');css.textContent=`
#count2,#cheer{gap:6px}#count2 p,#cheer p{font-size:clamp(20px,2.2vw,30px)}
#big{font-weight:700;font-size:clamp(76px,11.5vw,168px);line-height:.95;font-variant-numeric:tabular-nums;color:var(--lemon);letter-spacing:-.02em;text-shadow:0 5px 0 #050818}
#count2.near{align-items:center;text-align:center}#count2.near h2,#count2.near p{display:none}
#count2.near #big{font-size:min(62vh,38vw);animation:thump .95s cubic-bezier(.2,1.5,.4,1)}
@keyframes thump{0%{transform:scale(1.5);opacity:.2}35%{transform:scale(1);opacity:1}}
#cheer h2{font-size:clamp(46px,7vw,104px)}#cheer b{font-size:clamp(70px,12vw,180px);line-height:.95;color:var(--lemon);text-shadow:0 5px 0 #050818}
@media(max-aspect-ratio:1/1){#count2,#cheer{align-items:center;text-align:center;padding-top:60px}#count2.near #big{font-size:46vw}}`;
document.head.append(css);
$('hello').hidden=true;
$('shut').insertAdjacentHTML('beforebegin',`<section class="side" id="count2"><h2 id="until"></h2><div id="big" role="timer"></div><p id="with">Get ready to shout it with Ghost.</p></section>
<section class="side" id="cheer" hidden><h2>Happy New Year!</h2><b id="year"></b><p>From Ghost, to everyone here.</p></section>`);
let end=null,info=null,shown='',voice=null,over=0,next=0;const sparks=[],rockets=[];
async function sync(){const a=performance.now();try{const r=await ask('state'),b=performance.now();info=r;end=b+r.left*1000-(b-a)/2;$('year').textContent=r.year;$('until').textContent=r.year+' starts in'}
 catch(e){if(!info)$('until').textContent="Ghost Server isn't answering";console.warn(e)}}
async function getVoice(){if(!info?.sound)return;try{const r=await fetch(location.pathname.replace(/\/$/,'')+'/say');if(r.ok)voice=await sound().decodeAudioData(await r.arrayBuffer())}catch(e){console.warn(e)}}
sync().then(getVoice);const again=setInterval(()=>{if(!over&&(!end||end-performance.now()>30000))sync()},30000);
const text=s=>{s=max(1,ceil(s));const h=floor(s/3600),m=floor(s/60)%60,p=n=>String(n).padStart(2,'0');return h?`${h}:${p(m)}:${p(s%60)}`:s>60?`${m}:${p(s%60)}`:String(s)};
// Auld Lang Syne (traditional, 1788): [note, beats]
const TUNE=[[60,1],[65,1.5],[65,.5],[65,1],[69,1],[67,1.5],[65,.5],[67,1],[69,1],[65,1.5],[65,.5],[69,1],[72,1],[74,3],[74,1],[72,1.5],[69,.5],[69,1],[65,1],[67,1.5],[65,.5],[67,1],[69,1],[65,1.5],[62,.5],[62,1],[60,1],[65,3],
 [74,1],[72,1.5],[69,.5],[69,1],[65,1],[67,1.5],[65,.5],[67,1],[74,1],[72,1.5],[69,.5],[69,1],[72,1],[74,3],[74,1],[72,1.5],[69,.5],[69,1],[65,1],[67,1.5],[65,.5],[67,1],[69,1],[65,1.5],[62,.5],[62,1],[60,1],[65,3]];
const HARMONY=[[53,57,60],[52,55,60],[53,57,60],[53,58,62],[53,57,60],[52,55,60],[53,58,62],[53,57,60]];
function sing(ac,bus,t){const b=60/104;let at=0;for(const[n,len]of TUNE){Song.tone(ac,bus,t+at*b,n+12,len*b*.95+.12,.12,'triangle',0,.02);Song.tone(ac,bus,t+at*b,n,len*b*.95+.1,.05,'sawtooth',1500,.02);at+=len}
 for(let bar=0;bar<16;bar++)HARMONY[bar%8].forEach((n,i)=>{for(const k of[0,2])Song.tone(ac,bus,t+(1+bar*4+k)*b+i*.03,n,b*2,.055,'triangle',0,.02)});return at*b}
const loud=()=>info?.sound&&ctx.ac()?ctx:null;
function bang(size){const c=loud();if(!c)return;const ac=c.ac(),t=ac.currentTime;Song.hiss(ac,c.bus(),t,1.1,.05+.07*size,900,'lowpass',.7,120);Song.hiss(ac,c.bus(),t+.12,.7,.025*size,5200)}
const COL=[[255,226,122],[255,125,180],[111,240,207],[106,168,255],[255,157,110],[200,150,255]];
function launch(){const{W,H}=ctx.size();rockets.push({x:W*(.08+random()*.84),y:H,to:H*(.10+random()*.38),v:H*(.75+random()*.3),c:COL[floor(random()*6)],kind:floor(random()*3)})}
function blow(r){const{H}=ctx.size(),n=calm?26:r.kind===1?64:52,R=H*(.20+random()*.17),c2=COL[floor(random()*6)];
 for(let i=0;i<n&&sparks.length<700;i++){const a=i/n*2*PI+random()*.08,v=R*(r.kind===1?(i%2?1.5:.85):r.kind===2?.35+random()*1.4:1.35+random()*.15),life=1.3+random()*.7;sparks.push({x:r.x,y:r.y,vx:cos(a)*v,vy:sin(a)*v,c:i%2?r.c:c2,life,full:life,s:1.6+random()*1.6})}bang(.5+random()*.5)}
function fireworks(c,dt){if(over&&!calm||over&&random()<.3){next-=dt;if(next<0){launch();next=(performance.now()-over<9000?.22:.8)+random()*.5;}}
 c.save();c.globalCompositeOperation='lighter';c.lineCap='round';
 for(let i=rockets.length;i--;){const r=rockets[i];r.y-=r.v*dt;c.strokeStyle=`rgba(${r.c},.8)`;c.lineWidth=3;c.beginPath();c.moveTo(r.x,r.y);c.lineTo(r.x,r.y+26);c.stroke();if(r.y<=r.to){rockets.splice(i,1);blow(r)}}
 for(let i=sparks.length;i--;){const p=sparks[i];p.life-=dt;if(p.life<=0){sparks.splice(i,1);continue}const k=1-dt*1.6;p.vx*=k;p.vy=p.vy*k+70*dt;p.x+=p.vx*dt;p.y+=p.vy*dt;c.globalAlpha=min(1,p.life/p.full*1.7);c.strokeStyle=`rgb(${p.c})`;c.lineWidth=p.s*1.5;c.beginPath();c.moveTo(p.x-p.vx*.055,p.y-p.vy*.055);c.lineTo(p.x,p.y);c.stroke()}
 c.restore()}
function cheer(){over=performance.now();clearInterval(again);show('cheer');burst(calm?60:260);for(let i=0;i<(calm?1:5);i++)launch();
 const c=loud();if(!c)return;const ac=c.ac(),b=c.bus(),t=ac.currentTime;Song.finale(ac,b,t+.02);let wait=2.6;
 if(voice){const s=ac.createBufferSource(),g=ac.createGain();g.gain.value=1.5;s.buffer=voice;s.connect(g).connect(b);s.start(t+1);wait=1.4+voice.duration}
 sing(ac,b,t+max(2.6,wait))}
return{phase:'count2',fireworks,near:()=>end&&!over?max(0,(end-performance.now())/1000):99,over:()=>over,
 step(){if(over){if(performance.now()-over>180000){over=Infinity;leave()}else if(random()<.006)burst(24);return}
  if(!end)return;const left=(end-performance.now())/1000;if(left<=0)return cheer();const s=text(left);if(s===shown)return;shown=s;$('big').textContent=s;
  if(left<=10){const el=$('count2');el.classList.add('near');$('big').style.animation='none';void $('big').offsetWidth;$('big').style.animation='';const c=loud();if(c)Song.tick(c.ac(),c.bus(),c.ac().currentTime,left<=3)}},
 test(s){end=performance.now()+s*1000}}};
