// "Two Minute Bubbles": the tune for a house with no songs of its own yet. 128 beats a minute, 64 bars, exactly 2:00.
// Every quarter of the mouth is 16 bars. Everything is made with Web Audio; there are no recordings.
window.Song=(()=>{
const BPM=128,BEAT=60/BPM,BAR=4*BEAT,END=120;
const hz=m=>440*2**((m-69)/12);
const CHORDS=[[53,57,60],[55,59,62],[52,55,59],[57,60,64]],ROOTS=[41,43,40,45];
const T={c:72,d:74,e:76,f:77,g:79,a:69,b:71,A:81};
// one letter = half a beat; - holds, . rests
const HOOK=['a.caa.ga','b.dbb.ag','g.gbe-d.','c.bagae.','a.cac-d.','b.dbd-e.','g-e.d.bg','a---..ea'];
const HOOK2=['c-c.d.c.','d-d.e.d.','e.g.e.d.','c.d.e---','c-c.d.f.','e.d.b.d.','g.e.g.A.','A---g.e.'];
let noiseBuf;
function noise(c){if(noiseBuf&&noiseBuf.sampleRate===c.sampleRate)return noiseBuf;const b=c.createBuffer(1,c.sampleRate*2,c.sampleRate),d=b.getChannelData(0);let s=7;for(let i=0;i<d.length;i++){s=(s*16807)%2147483647;d[i]=s/1073741823-1}return noiseBuf=b}
function env(c,out,t,peak,attack,length){const g=c.createGain();g.gain.setValueAtTime(.0001,t);g.gain.exponentialRampToValueAtTime(peak,t+attack);g.gain.exponentialRampToValueAtTime(.0001,t+length);g.connect(out);return g}
function tone(c,out,t,m,len,vol,type='triangle',cut=0,attack=.006){
  const g=env(c,out,t,vol,attack,len),o=c.createOscillator();o.type=type;o.frequency.value=hz(m);
  if(cut){const f=c.createBiquadFilter();f.type='lowpass';f.frequency.setValueAtTime(cut*2.2,t);f.frequency.exponentialRampToValueAtTime(cut,t+len);f.Q.value=2;o.connect(f).connect(g)}else o.connect(g);
  o.start(t);o.stop(t+len+.03)}
function hiss(c,out,t,len,vol,freq,type='highpass',q=.7,to=0){
  const g=env(c,out,t,vol,.004,len),n=c.createBufferSource(),f=c.createBiquadFilter();n.buffer=noise(c);n.loop=true;f.type=type;f.Q.value=q;f.frequency.setValueAtTime(freq,t);if(to)f.frequency.exponentialRampToValueAtTime(to,t+len);
  n.connect(f).connect(g);n.start(t,(t*.37)%1.5);n.stop(t+len+.03)}
function kick(c,out,t,v=.9){const g=env(c,out,t,v,.003,.3),o=c.createOscillator();o.frequency.setValueAtTime(150,t);o.frequency.exponentialRampToValueAtTime(46,t+.11);o.connect(g);o.start(t);o.stop(t+.32)}
function clap(c,out,t){for(const d of[0,.012,.026])hiss(c,out,t+d,d>.02?.16:.03,.26,1500,'bandpass',.9)}
function melody(c,out,t,line,up,vol){
  for(let i=0;i<8;i++){const k=line[i];if(k==='.'||k==='-')continue;let n=1;while(line[i+n]==='-')n++;
    const at=t+i*BEAT/2,len=Math.max(.2,n*BEAT/2*.95);tone(c,out,at,T[k]+up,len+.08,vol,'square',1500);tone(c,out,at,T[k]+12+up,len*.6+.05,vol*.55,'sine')}}
/** One bar of the song, starting at audio time [t]. */
function bar(c,out,n,t){
  const q=n>>2>>2,at=n%16,up=q===3?2:0,ch=n%4,quiet=n>=32&&n<38,rise=at>=14&&n<62,last=n===63,B=i=>t+i*BEAT;
  if(at===0){hiss(c,out,t,1.4,.16,5000);[0,4,7,12].forEach((s,i)=>tone(c,out,t+i*.055,84+s+up-12,.9,.08,'sine'))}
  if(!quiet)for(let b=0;b<4;b++)if(!(last&&b>1))kick(c,out,B(b));
  if(at===15&&n<63)for(let i=0;i<8;i++)hiss(c,out,t+i*BEAT/2,.09,.05+.02*i,2200,'bandpass',.8);
  if(rise&&at===14)hiss(c,out,t,BAR*2,.11,500,'bandpass',1.4,7000);
  if(n>=4||q)for(const b of[1,3])if(!quiet||b===3)clap(c,out,B(b));
  if(n>=2&&!quiet)for(let i=0;i<8;i++)hiss(c,out,t+i*BEAT/2,i%2?.09:.035,i%2?.11:.05,8200);
  // the toothbrush is part of the band: swish, swosh
  for(let i=0;i<8;i++)hiss(c,out,t+i*BEAT/2,.13,quiet?.11:.05,i%2?3300:2500,'bandpass',1.3,i%2?2300:3600);
  if(!quiet)for(let i=0;i<8;i++)tone(c,out,t+i*BEAT/2,ROOTS[ch]+up+(i%2?12:0),.2,i%2?.2:.27,'sawtooth',420);
  else tone(c,out,t,ROOTS[ch],BAR*.95,.2,'triangle');
  for(let b=0;b<4;b++)for(const m of CHORDS[ch])tone(c,out,B(b+.5),m+12+up,quiet?.45:.17,quiet?.05:.055,'sawtooth',1300);
  if(q===1||q===3||quiet)for(let i=0;i<16;i++){const k=CHORDS[ch];tone(c,out,t+i*BEAT/4,k[i%3]+24+up+(i%6>2?12:0),.11,quiet?.05:.028,'triangle')}
  if(q===0?at>=8:q===2?n>=40:true){const second=q===1&&at>=8||q===2;melody(c,out,t,(second?HOOK2:HOOK)[n%8],up,.075);if(q===3&&at>=8)melody(c,out,t,HOOK2[n%8],up-12,.045)}
}
function finale(c,out,t){for(const m of[41,53,60,65,69,72,77,81])tone(c,out,t,m+2,2.6,.09,'sawtooth',1800,.01);kick(c,out,t,1);hiss(c,out,t,2.4,.2,4200);[0,4,7,12,16,19,24].forEach((s,i)=>tone(c,out,t+.12+i*.07,79+s,1.1,.09,'sine'))}
function pop(c,out,t){const g=env(c,out,t,.3,.003,.12),o=c.createOscillator();o.frequency.setValueAtTime(420,t);o.frequency.exponentialRampToValueAtTime(1500,t+.07);o.connect(g);o.start(t);o.stop(t+.14);tone(c,out,t+.05,96,.25,.06,'sine')}
function tick(c,out,t,high){tone(c,out,t,high?84:72,high?.5:.18,.2,'triangle')}
function mix(c){const g=c.createGain(),k=c.createDynamicsCompressor();k.threshold.value=-14;k.ratio.value=5;k.attack.value=.004;k.release.value=.16;g.connect(k).connect(c.destination);return g}
return{BPM,BEAT,BAR,END,bar,finale,pop,tick,mix,tone,hiss}})();
