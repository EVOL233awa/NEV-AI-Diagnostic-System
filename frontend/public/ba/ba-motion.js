/* BA Motion Kit v0.8.0 — adopted from the user-supplied BA-Motion v0.8 acceptance file.
   Original canvas artwork reconstructed from timing references. No original footage,
   game binaries, network calls or embedded media. The optional sweep mascot image is
   supplied by the host through opts.mascotImage; it is never bundled here.
   API: BAMotion.draw(ctx, id, t, opts) and BAMotion.play(ctx, id, opts).
   play() honours prefers-reduced-motion unless opts.reducedMotion === false. */
/*
 * BA Motion Kit v0.8 — original canvas artwork reconstructed from user-supplied timing references.
 * Both boot themes use the accepted Plana motion, with different palettes.
 * Optional sweep mascot image is supplied by the host; the core has no network calls or embedded media. UMD: browser + CommonJS.
 * Core entry point draw(ctx, id, t, {width,height,fit,loading,clear}); t is in seconds.
 */
(function(root,factory){const api=factory();if(typeof module==='object'&&module.exports)module.exports=api;else root.BAMotion=api;})(globalThis,function(){
'use strict';
const W=1280,H=592;
const timelines=Object.freeze({
 arona:Object.freeze({duration:1.83, shards:.033, covered:.567, loading:1.333, reveal:1.467, clear:1.567, referenceOffset:6.500}),
 plana:Object.freeze({duration:1.83, shards:.033, covered:.567, loading:1.333, reveal:1.467, clear:1.567, referenceOffset:.500}),
 sweep:Object.freeze({duration:1.76, enter:.265, seated:.365, firstBlue:.398, outer:.730, flash:.863, complete:.896, exit:1.161, empty:1.327, clear:1.720, referenceOffset:0})
});
const clip=(x,l=0,h=1)=>Math.max(l,Math.min(h,x)),mix=(a,b,p)=>a+(b-a)*p;
const ramp=(t,a,b)=>clip((t-a)/(b-a)),out=t=>1-(1-clip(t))**3,sm=t=>{t=clip(t);return t*t*(3-2*t)};
const hash=i=>{const n=Math.sin(11.17+i*97.72)*93417.121;return n-Math.floor(n)};
function g(c,x,y,X,Y,st){const v=c.createLinearGradient(x,y,X,Y);st.forEach(([p,k])=>v.addColorStop(p,k));return v}
function rad(c,x,y,r,k){const a=c.createRadialGradient(x,y,0,x,y,r);a.addColorStop(0,k);a.addColorStop(1,k.slice(0,7)+'00');return a}
function rect(c,x,y,w,h,k){c.fillStyle=k;c.fillRect(x,y,w,h)}
function rr(c,x,y,w,h,r,k,stroke,l=1){c.beginPath();c.roundRect(x,y,w,h,r);if(k){c.fillStyle=k;c.fill()}if(stroke){c.lineWidth=l;c.strokeStyle=stroke;c.stroke()}}
function polygon(c,p,k,s,l=1){c.beginPath();p.forEach(([x,y],i)=>i?c.lineTo(x,y):c.moveTo(x,y));c.closePath();if(k){c.fillStyle=k;c.fill()}if(s){c.lineWidth=l;c.strokeStyle=s;c.stroke()}}
function softTri(c,p,fill,r=9){c.beginPath();for(let j=0;j<3;j++){const a=p[(j+2)%3],b=p[j],d=p[(j+1)%3];const l=Math.hypot(a[0]-b[0],a[1]-b[1])||1,m=Math.hypot(d[0]-b[0],d[1]-b[1])||1;
 const u=[b[0]+(a[0]-b[0])*r/l,b[1]+(a[1]-b[1])*r/l],v=[b[0]+(d[0]-b[0])*r/m,b[1]+(d[1]-b[1])*r/m];j?c.lineTo(...u):c.moveTo(...u);c.quadraticCurveTo(b[0],b[1],v[0],v[1]);}
 c.closePath();c.fillStyle=fill;c.fill()}
function line(c,x,y,X,Y,k,l=1){c.beginPath();c.moveTo(x,y);c.lineTo(X,Y);c.lineWidth=l;c.strokeStyle=k;c.stroke()}
function ell(c,x,y,rx,ry,k,stroke,l=1,rot=0){c.beginPath();c.ellipse(x,y,rx,ry,rot,0,Math.PI*2);if(k){c.fillStyle=k;c.fill()}if(stroke){c.strokeStyle=stroke;c.lineWidth=l;c.stroke()}}
function withA(c,a,fn){if(a<=0)return;c.save();c.globalAlpha*=clip(a);fn();c.restore()}
function txt(c,s,x,y,n,color,align='center',weight=700){c.font=weight+' '+n+'px "BA CJK","Microsoft YaHei","PingFang SC",sans-serif';c.textAlign=align;c.textBaseline='middle';c.fillStyle=color;c.fillText(s,x,y)}
function hex(c,x,y,r,k,s,l=1){polygon(c,Array.from({length:6},(_,i)=>[x+Math.cos(Math.PI*(i+.5)/3)*r,y+Math.sin(Math.PI*(i+.5)/3)*r]),k,s,l)}
function cross(c,x,y,s,k,w=1){line(c,x-s,y,x+s,y,k,w);line(c,x,y-s,x,y+s,k,w)}
function sigma(c,x,y,r,ring='#ffffffb8',fill='#fffffff7'){
 c.save();c.translate(x,y);c.scale(r/144,r/144);
 ell(c,0,0,141,142,null,ring,12);
 // Six tessellated pieces of the angled sigil, rather than a typeface.
 polygon(c,[[-77,-77],[-51,-117],[51,-117],[75,-77]],fill);
 polygon(c,[[23,-76],[75,-76],[50,-36]],fill);
 polygon(c,[[-27,-77],[26,-1],[0,37],[-52,-39]],fill);
 polygon(c,[[26,-1],[77,78],[26,78],[0,37]],fill);
 polygon(c,[[-50,37],[-23,77],[-51,115],[-75,77]],fill);
 polygon(c,[[-23,77],[77,77],[52,115],[-51,115]],fill);
 c.restore();
}
const thc={arona:['#a5eef7','#c2efff','#e3f7ff','#80cfe5','#b5e4f6','#fffafd','#c2dfeb','#e8f6ff','#bfebff','#66cee9','#71c8eb'],
 plana:['#bdadf7','#cfc4ff','#f3e3ff','#9e8ce5','#b8a6ed','#fff1fa','#e8bed4','#ffe9f9','#efcbff','#ff8dbc','#f088e9']};
// Centre/scale fitted against source-clip edges on every 30fps frame; off-screen
// vertices are estimates. Each polygon template has a fixed facing, except the three
// explicitly measured pieces. Rotations are signed in screen coordinates (y down).
const triangleTracks=[{"template":[[-112.223,72.68],[-19.923,-155.97],[132.147,83.29]],"entry":[[-139.667,314.667,1.0],[42.333,236.667,1.0],[142.59,236.993,1.0],[202.383,215.063,0.998],[216.38,210.097,0.991],[222.913,209.6,1.0],[226.49,207.893,1.002],[230.623,205.637,0.997],[235.79,204.643,1.009],[237.893,203.563,1.017],[239.28,203.343,1.025]],"angleDeg":[1.139,1.139,1.139,1.139,1.139,-0.011,-0.641,-1.261,-2.371,-2.461,-3.441,-3.441,-3.671,-4.371,-4.591,-4.801,-5.011]},{"template":[[-108.27,-25.933],[83.52,-64.073],[24.75,90.007]],"entry":[[293.0,-309.0,0.987],[349.0,-206.0,0.987],[334.0,-149.0,0.987],[385.693,-14.331,1.051],[404.018,24.93,1.032],[413.53,46.293,1.0],[421.367,50.923,1.001],[428.503,54.3,1.013],[434.037,57.657,1.016],[439.173,60.457,1.029],[441.527,63.527,1.032]],"angleDeg":[]},{"template":[[-105.353,-49.233],[103.647,-45.233],[1.707,94.467]],"entry":[[884.333,-308.333,1.004],[814.333,-210.333,1.004],[767.333,-146.333,1.004],[715.391,-18.625,1.022],[704.308,19.106,1.002],[701.2,31.615,1.002],[701.255,34.497,1.013],[701.864,36.182,1.031],[702.56,37.471,1.048],[703.377,38.283,1.061],[704.337,39.19,1.076]],"angleDeg":[]},{"template":[[-156.283,-5.973],[103.317,-117.543],[52.967,123.517]],"entry":[[1307.333,-99.0,1.007],[1192.333,-31.0,1.007],[1115.0,0.0,1.088],[1052.913,84.013,0.982],[1032.647,104.323,0.993],[1025.753,108.463,1.0],[1018.097,110.773,1.003],[1012.787,114.497,1.003],[1008.603,116.987,1.01],[1004.953,119.263,1.024],[1001.763,120.183,1.034]],"angleDeg":[]},{"template":[[-72.32,-29.493],[49.54,-44.593],[22.78,74.087]],"entry":[[1278.603,374.72,1.008],[1104.603,333.72,1.008],[918.497,299.99,1.01],[789.157,277.18,0.982],[768.797,273.243,0.999],[765.44,273.603,1.0],[764.933,272.94,1.004],[763.053,271.96,0.996],[760.963,272.07,1.018],[759.093,271.06,1.01],[757.923,271.533,1.046]],"angleDeg":[]},{"template":[[-147.23,-54.69],[96.75,-91.03],[50.48,145.72]],"entry":[[204.0,811.667,1.005],[224.0,683.667,1.005],[187.36,578.05,1.033],[211.714,542.722,0.998],[225.733,528.913,0.992],[230.69,524.32,1.0],[233.57,521.74,1.005],[235.927,519.227,1.003],[237.863,516.293,1.002],[239.913,514.897,1.008],[240.4,513.337,1.021]],"angleDeg":[]},{"template":[[-134.587,2.813],[69.173,-134.627],[65.413,131.813]],"entry":[[542.667,956.333,0.999],[552.667,790.333,0.999],[538.667,696.333,0.999],[530.717,593.007,0.982],[525.319,569.659,0.989],[522.811,561.433,1.0],[521.137,558.087,1.011],[519.691,556.347,1.017],[518.607,554.745,1.024],[517.682,553.209,1.032],[517.093,550.973,1.046]],"angleDeg":[]},{"template":[[-129.163,104.41],[-28.673,-133.82],[157.837,29.41]],"entry":[[1043.0,859.333,1.002],[948.0,732.333,1.002],[945.767,640.783,1.02],[899.038,597.457,1.017],[884.248,577.157,1.004],[883.035,568.213,1.003],[881.344,565.333,1.015],[879.565,563.546,1.03],[877.838,562.019,1.044],[876.376,560.76,1.057],[874.96,559.547,1.069]],"angleDeg":[]},{"template":[[-185.093,-117.42],[158.077,-100.91],[27.017,218.33]],"entry":[[238.903,716.333,0.971],[302.903,569.333,0.971],[310.8,569.84,0.941],[357.353,483.4,0.993],[391.72,421.587,0.996],[405.493,393.19,1.0],[411.453,386.293,0.996],[415.167,381.647,1.002],[418.857,377.033,1.009],[420.49,374.097,1.014],[421.21,371.613,1.024]],"angleDeg":[-2.274,-2.274,-2.274,-1.654,-1.334,-0.004,0.936,1.866,2.806,3.736,4.656,5.086,5.486,6.616,6.616,6.956,7.646]},{"template":[[-106.517,-115.84],[156.583,-9.32],[-50.067,125.16]],"entry":[[1470.333,36.667,0.92],[1311.333,94.667,0.92],[936.667,33.333,1.033],[867.122,54.477,0.953],[824.407,95.96,0.989],[814.667,112.21,1.0],[810.267,118.933,0.994],[808.64,123.953,1.006],[806.497,127.743,0.998],[804.407,132.273,1.012],[803.5,135.873,1.027]],"angleDeg":[-3.201,-3.201,-3.201,-3.201,-3.201,-0.001,2.629,4.699,6.229,7.719,8.699,9.859,10.989,11.639,12.139,12.159,12.159]},{"template":[[-45.02,49.9],[-19.43,-52.71],[64.45,2.81]],"entry":[[1011.667,787.0,1.016],[874.667,638.0,1.016],[806.337,488.173,0.997],[743.783,441.86,0.983],[702.187,411.843,1.008],[684.6,397.96,1.0],[680.867,395.407,1.001],[679.833,393.76,0.987],[677.357,392.233,0.989],[674.623,392.28,1.011],[673.013,389.537,1.027]],"angleDeg":[]}];
const visibility=[.12,1.52,1.43,1.45,.45,1.35,1.90,1.61,1.47,1.34,1.70];
const spreadStart=.400, spreadFinish=.5333333333333333, spreadFinal=1.051;
function spreadAt(t){const x=ramp(t,spreadStart,spreadFinish);return 1+(spreadFinal-1)*(.32*x+.68*x*x)}
// Continuous monotone cubic sampling removes velocity jumps without overshooting a filmed anchor.
function rowSample(a,f,k){
 const u=clip(f,0,a.length-1),i=Math.floor(u);if(i>=a.length-1)return a[i][k];
 const x=u-i,A=a[i][k],B=a[i+1][k],d=B-A,
   dl=i?A-a[i-1][k]:d,dr=i+2<a.length?a[i+2][k]-B:d;
 const hm=(v,w)=>v*w<=0?0:2*v*w/(v+w);
 return (2*x**3-3*x*x+1)*A+(x**3-2*x*x+x)*hm(dl,d)+(-2*x**3+3*x*x)*B+(x**3-x*x)*hm(d,dr);
}
function trackedSourceFrame(t){
 return t<=.1?t*30:3+6*ramp(t,.1,spreadStart);
}
function trackedAngle(t,i){
 const v=triangleTracks[i].angleDeg;if(!v.length)return 0;
 // The reliable first angles are held until present; one-way rotation is completed
 // before common group expansion. The middle/big purple triangles turn clockwise;
 // the common large left triangle turns counterclockwise.
 const f=t<=.1333334?t*30:4+12*ramp(t,.1333334,spreadStart),j=Math.min(15,Math.floor(f));
 return mix(v[j],v[j+1],f-j)*Math.PI/180;
}
const glyphX=[-65,169,222,280,304,315,320,324,327,329,330,331,331.5,332,332,332,332];
const glyphGrid=['tri','times','circle','plus','tri','plus','plus','plus','times'];
function sampleFrame(a,t,phase=0){
 const f=clip(t*30+phase,0,a.length-1),i=Math.floor(f);return mix(a[i],a[Math.min(i+1,a.length-1)],f-i);
}
function glyph(c,shape,x,y,s,color,l){
 if(shape==='plus'){cross(c,x,y,s,color,l);return}
 if(shape==='times'){let a=s*.7;line(c,x-a,y-a,x+a,y+a,color,l);line(c,x-a,y+a,x+a,y-a,color,l);return}
 if(shape==='circle'){ell(c,x,y,s*.74,s*.74,null,color,l);return}
 polygon(c,[[x,y-s*.90],[x-s*.79,y+s*.52],[x+s*.79,y+s*.52]],null,color,l);
}
function curtain(c,id,t,opts){
 const m=timelines[id],pink=id==='plana';
 if(t<m.shards||t>=m.clear)return;
 if(t<m.covered){
  let d=out(ramp(t,m.shards,m.shards+.09));
  rect(c,0,0,W,H,'rgba(21,16,30,'+(.52*d)+')');
  const cs=thc[id],n=triangleTracks.length;
  // The initial transient badge precedes the second, bright badge on the opaque plate.
  const markIn=out(ramp(t,.033,.069)),markOut=1-sm(ramp(t,.122,.300));
  const markR=mix(102,94,sm(ramp(t,.068,.296)));
  withA(c,markIn*markOut*.51,()=>sigma(c,640,289,markR,pink?'#f3a3bd34':'#cefaff34',pink?'#efa4b7cb':'#d9fcffcb'));
  const groupScale=spreadAt(t),sf=trackedSourceFrame(t);
  for(let i=0;i<n;i++){
   const track=triangleTracks[i],alphaIn=sm(ramp(sf,visibility[i],visibility[i]+1.25));
   if(!alphaIn)continue;
   const cx=rowSample(track.entry,sf,0),cy=rowSample(track.entry,sf,1),localScale=rowSample(track.entry,sf,2);
   const a=trackedAngle(t,i),cs0=Math.cos(a),sn0=Math.sin(a);
   const pts=track.template.map(([x,y])=>[
     640+(cx-640+localScale*(cs0*x-sn0*y))*groupScale,
     296+(cy-296+localScale*(sn0*x+cs0*y))*groupScale]);
   const opacity=([.74,.73,.80,.64,.74,.76,.58,.76,.78,.76,.66][i])*alphaIn;
   withA(c,opacity,()=>{
    const lig=g(c,cx-126,cy-142,cx+125,cy+148,[[0,cs[i]],[.58,cs[i]],[1,'#fff7ff']]);
    softTri(c,pts,lig,(7+(i%4)*2)*groupScale);
   });
   if(opts.trace){
    const moving=track.angleDeg.length!==0,tx=640+(cx-640)*groupScale,ty=296+(cy-296)*groupScale;
    const color=moving?'#fef153':'#80eeff';
    polygon(c,pts,null,color,1.7);cross(c,tx,ty,7,color,2);
    txt(c,'T'+i+'  '+Math.round(tx)+','+Math.round(ty),tx+12,ty-9,14,'#17293c','left',800);
   }
  }
  if(t>.022){
   const x0=sampleFrame(glyphX,t), rowY=[81,272,481], grid=glyphGrid;
   for(let i=0;i<grid.length;i++){
    const shape=grid[i],row=(i/3)|0,col=i%3,x=x0+col*241,y=rowY[row]+(col===2?1:0);
    const age=t-.025,phase=(col-1)*.141+(row-1)*.23+.32,hz=7.2+(i%3)*.24;
    const wave=.5+.5*Math.sin(age*hz*Math.PI*2+phase);
    const pulse=.23+.77*wave**1.30;
    const appear=out(ramp(t,.022,.075)),power=(shape==='plus'?1:shape==='circle'?.83:.92)*(row===2?.91:1);
    const r=(shape==='plus'?16:shape==='circle'?14:15)*mix(.95,1.02,pulse);
    withA(c,appear*power*pulse,()=>{
      c.save();c.shadowColor='#ffffffaa';c.shadowBlur=3.2;
      glyph(c,shape,x,y,r,'#fffbf7',shape==='plus'?2.65:2.35);
      c.restore();
    });
   }

  }
 }else{
  const q=ramp(t,m.reveal-.02,m.clear),sy=q<=0?1:(1-q)**1.25;
  c.save();c.translate(0,H/2);c.scale(1,Math.max(.008,sy));c.translate(0,-H/2);
  rect(c,0,0,W,H,pink?g(c,0,0,0,H,[[0,'#c2bdf1'],[.57,'#d5c6f2'],[1,'#e8d6f6']]):g(c,0,0,0,H,[[0,'#b2ddf4'],[.57,'#c7e4f4'],[1,'#e0deef']]));
  for(let j=-1;j<5;j++)for(let i=-1;i<9;i++){
    const x=i*201+((j&1)?100.5:0),y=j*147+10,k=hash(i+82*j+205);
    const pts=(i+j)%2?[[x,y],[x+206,y],[x+103,y+147]]:[[x+103,y],[x,y+147],[x+206,y+147]];
    polygon(c,pts,k>.48?(pink?'#f9eeff1d':'#f5fcff1d'):(pink?'#a797e118':'#76b6df18'));
  }
  const up=out(ramp(t,m.covered-.01,m.covered+.07));
  rect(c,449,97,382,382,rad(c,640,288,191,pink?'#f2d8ff60':'#edf7ff60'));
  withA(c,.96,()=>sigma(c,640,288,145,pink?'#f8d9fcde':'#edf8ffde','#fffffff5'));
  if(q<=0 && t>=m.loading && opts.loading!==false){
   const x=997,y=545, dots='…';txt(c,'正在加载中'+dots,x+140,y,22,pink?'#755e8e':'#527d95','right',800);
   ell(c,1161,y+3,10,13,'#fff9ff','#7695aa',1.5);
   ell(c,1157,y-10,3,7,'#fff9ff','#7695aa',1.3,-.35);ell(c,1165,y-10,3,7,'#fff9ff','#7695aa',1.3,.35);
  }
  if(q===0&&up<1)withA(c,(1-up)*.10,()=>rect(c,0,0,W,H,'#fff'));
  c.restore();
 }
}
const pathCache=new Map();
function path(c,d,k,s,l=1.4){let p=pathCache.get(d);if(!p){p=new Path2D(d);pathCache.set(d,p)}if(k){c.fillStyle=k;c.fill(p)}if(s){c.lineJoin='round';c.lineCap='round';c.lineWidth=l;c.strokeStyle=s;c.stroke(p)}}
function chibi(c,x,y,p){
  // Public bundle deliberately uses a neutral geometric demo instead of depicting a game character.
  withA(c,0.92,()=>sigma(c,x+97,y+117,73*p,'#b8fcffcf','#f1ffff'));
}
function danger(c,x,y,r,a){withA(c,a,()=>{
 c.save();c.shadowColor='#ffa9bd';c.shadowBlur=7;
 softTri(c,[[x,y-r],[x-r*.93,y+r*.69],[x+r*.93,y+r*.69]],'#f47098cc',3);
 softTri(c,[[x,y-r*.73],[x-r*.66,y+r*.5],[x+r*.66,y+r*.5]],'#637f9c',2);
 line(c,x,y-r*.36,x,y+r*.19,'#ffa3b9',4);ell(c,x,y+r*.33,2.7,2.7,'#ff9eb7');c.restore();
})}
// Source video sampled at 30.151 fps: exterior lattice appears cell by cell.
const sweepOuterCenters=[[40,-13],[160,-13],[280,-13],[400,-13],[880,-13],[1000,-13],[1120,-13],[1240,-13],[-20,90],[100,90],[220,90],[340,90],[940,90],[1060,90],[1180,90],[1300,90],[40,194],[160,194],[280,194],[1000,194],[1120,194],[1240,194],[-20,297],[100,297],[220,297],[1060,297],[1180,297],[1300,297],[40,400],[160,400],[280,400],[1000,400],[1120,400],[1240,400],[-20,504],[100,504],[220,504],[340,504],[460,504],[580,504],[700,504],[820,504],[940,504],[1060,504],[1180,504],[1300,504],[40,608],[160,608],[280,608],[400,608],[520,608],[640,608],[760,608],[880,608],[1000,608],[1120,608],[1240,608]];
const sweepOuterFrames=[[0,0,0,0,0,0,3237,8917,8917,8402,10154,10154,10118,8690,8589,5056,16],[0,0,0,0,6483,10141,10141,7700,10173,10172,8400,9803,9702,4141,3,14,19],[0,0,0,0,10151,10151,10132,10200,10196,9820,10116,10107,5262,911,9,20,20],[0,0,0,8108,10146,10141,10194,10187,10124,10120,9811,5959,9,0,8,19,21],[0,0,0,8209,10144,10135,10196,10188,10125,10119,10111,6060,8,0,4,19,20],[0,0,0,0,10146,10146,10129,10200,10192,9616,9810,10005,4856,1010,8,22,23],[0,0,0,0,6077,10139,10138,7596,10171,10171,8093,9497,9497,3838,2,17,21],[0,0,0,0,0,0,2936,8715,8715,8101,10155,10155,10117,8486,8486,4853,17],[0,0,0,0,0,0,0,8815,8815,8815,10152,10152,10152,9494,9292,8591,17],[0,0,0,0,4350,5469,10133,10134,7793,10162,10162,7078,8989,8989,3030,11,16],[0,0,0,0,9109,10164,10158,8808,10188,10179,7376,8585,8383,2525,1,84,72],[0,0,6273,6273,9840,10089,10089,10046,10115,9597,6262,2929,2,0,2,83,86],[0,0,6069,6069,9740,10090,10091,10147,10115,9597,6161,2727,3,0,0,83,86],[0,0,0,0,9108,10166,10159,8505,10188,10179,7174,8282,8282,2323,1,85,87],[0,0,0,0,4150,5165,10134,10134,7591,10164,10164,7178,9091,9091,2626,11,16],[0,0,0,0,0,0,0,8916,8917,8917,10156,10153,10153,9294,9091,8593,17],[0,0,0,0,909,2833,9020,9020,6576,10156,10156,6672,8686,8686,2929,9,16],[0,0,0,0,10141,10141,9520,10192,10186,9008,10109,9902,4651,1010,1,16,15],[0,0,6272,6272,10139,10193,10193,10142,10110,9395,6161,3030,1616,0,2,83,86],[0,0,6997,6997,10154,10200,10200,10156,10130,10118,7081,3439,2031,3,9,100,81],[0,0,0,0,10143,10143,9623,10193,10187,8908,10008,10103,4852,1313,4,15,14],[0,0,0,0,1010,3034,9222,9222,6578,10156,10156,6671,8788,8788,2525,8,16],[0,0,0,0,0,0,0,8818,8818,8818,10153,10153,10153,9494,9191,8592,16],[0,0,0,0,4760,10134,10134,6383,10164,10164,7789,9192,9192,3333,1,13,18],[0,0,0,0,10165,10165,10123,10195,10192,8694,8889,8787,4243,707,4,83,85],[0,0,0,0,10167,10167,9816,10192,10190,7884,8181,8383,3737,0,0,84,80],[0,0,0,0,4860,10134,10134,6583,10165,10165,7790,9294,9193,3434,1,12,17],[0,0,0,0,0,0,0,8716,8716,8716,10153,10153,10153,9494,8989,8192,18],[0,0,0,0,707,2733,9020,9020,6477,10156,10156,6672,8788,8788,2727,9,17],[0,0,0,0,10144,10144,9722,10193,10187,9107,9907,9801,4552,909,2,15,17],[0,0,6582,6582,10146,10200,10200,10151,10121,10109,6771,3535,1822,0,7,86,86],[0,0,5972,5972,10141,10193,10193,10146,10115,9295,6060,2929,1314,0,3,86,80],[0,0,0,0,10143,10143,9623,10196,10189,9007,9604,10103,4550,909,4,17,18],[0,0,0,0,707,2734,9121,9121,6478,10155,10155,6672,8788,8787,2525,10,17],[0,0,0,0,0,0,0,8616,8717,8717,10153,10153,10153,9295,8989,8391,18],[0,0,0,0,4351,5367,10135,10135,7794,10164,10165,6877,8890,8890,2929,10,17],[0,0,0,0,9415,10164,10158,9014,10192,10184,7783,8686,8484,2828,3,75,81],[0,0,6478,6478,10142,10199,10199,10145,10117,10108,6568,3131,3,0,2,83,86],[0,0,6372,6372,10142,10193,10193,10145,10108,9899,6565,3232,2,0,3,85,90],[0,5462,5462,4951,9895,9793,9685,9725,9503,7278,3640,2525,0,0,3,82,85],[0,5464,5464,4955,9994,9994,9685,9727,9402,7479,3640,2525,2,0,4,82,85],[0,0,7578,7578,10132,10184,10184,10135,10106,10100,7474,4242,0,0,0,83,88],[0,0,7684,7684,10135,10186,10186,10134,10108,10102,7575,4343,3,0,2,83,85],[0,0,0,0,9613,10146,10139,9412,10170,10162,9090,10100,9999,3535,0,86,75],[0,0,0,0,4254,5367,10133,10133,7591,10164,10164,7078,8990,8989,2727,13,19],[0,0,0,0,0,0,0,8815,8815,8815,10157,10153,10153,9396,8586,8293,19],[0,0,0,0,0,0,3437,8817,8817,8507,10153,10154,10117,8790,8790,4753,18],[0,0,0,0,5369,10138,10138,7091,10168,10169,8294,9395,9194,4040,2,14,18],[0,0,0,0,10143,10144,10128,10194,10192,9511,9806,10002,5255,1,5,18,17],[0,0,0,9017,10144,10136,10200,10200,10122,10117,10112,6366,10,1,5,17,18],[0,0,0,8817,10147,10136,10200,10196,10119,10115,10110,6465,5,1,5,17,19],[0,0,9116,9116,10140,10200,10200,10136,10119,10111,7177,3535,3,1,5,12,19],[0,0,0,9016,10146,10135,10200,10200,10120,10114,10110,6363,7,1,5,18,19],[0,0,0,8917,10144,10135,10200,10200,10119,10115,10110,6567,9,2,5,17,18],[0,0,0,0,10145,10146,10129,10194,10193,9511,10012,10106,5158,2,4,17,19],[0,0,0,0,5470,10137,10136,7394,10172,10172,8597,9698,9497,4141,3,14,19],[0,0,0,0,0,0,3336,8818,8817,8405,10154,10154,10119,8489,8487,4654,19]];
const sweepOuterDt=.0331667;
function sweepOuter(c,t){
 const f=(t-.696500)/sweepOuterDt;
 if(f<=0||f>=16)return;
 const j=Math.floor(f),k=f-j;
 for(let i=0;i<sweepOuterCenters.length;i++){
  const [x,y]=sweepOuterCenters[i],row=sweepOuterFrames[i],v0=row[j],v1=row[j+1];
  const a=mix(Math.floor(v0/101),Math.floor(v1/101),k)/100;
  if(a<.025)continue;
  const q=mix(v0%101,v1%101,k)/100;
  withA(c,a*.83,()=>{
   const fill='rgb('+14+','+Math.round(mix(100,225,q))+','+Math.round(mix(174,255,q))+')';
   hex(c,x,y,64,fill);
   hex(c,x,y,61,null,'#55d9fa16',1.3);
  });
 }
}
const sweepLoadCells=[
 [13,13,0,0,0,0,0,18],
 [16,18,19,0,19,18,18,16],
 [24,24,22,22,22,24,21,21],
 [25,25,27,25,25,25,27,25],
 [0,28,28,28,28,28,28,0],
 [28,0,0,0,28,28,0,0]
];
// Gaps in the final pale tablet, observed in the supplied HD still.
const sweepFinishCells=[[0,1,2],[0,1,2,4,5,6,7],[0,1,2,3,4,5,6,7,8],
 [0,1,2,3,4,5,6,7],[0,2,3,4,5,6,7],[0,4,5]];
function sweepTileField(c,t,finish){
 if(finish){
  for(let row=0;row<sweepFinishCells.length;row++) for(const i of sweepFinishCells[row]){
   const x=305+82.55*i+(row%2?41.275:0),y=120+71.5*row;
   hex(c,x,y,44.6,g(c,x,y-48,x,y+48,[[0,'#3ebef095'],[1,'#5cc6ef79']]),'#38b9eea6',1.28);
   hex(c,x,y,42.2,null,'#a4e9fb6c',.9);
  }
 }else{
  const scroll=18*sm(ramp(t,.49,.858)),up=17*out(ramp(t,.399,.53));
  for(let row=0;row<sweepLoadCells.length;row++){

   for(let i=0;i<8;i++){
    const at=sweepLoadCells[row][i];if(!at)continue;
    const x=295+(row%2===0?45:0)+90*i+scroll,y=92+79.6*row-up;
    const z=sm(ramp(t,(at-1)*sweepOuterDt-.009,(at-1)*sweepOuterDt+.022));
    withA(c,1-z,()=>hex(c,x,y,49,'#ff9b42a9','#ffc69176',1.45));
    withA(c,z,()=>hex(c,x,y,49,'#4ebdf3ae','#6ad4fb96',1.4));
   }
  }
 }
}
function sweep(c,t,opts){
 const m=timelines.sweep;
 if(t<m.enter||t>=m.clear)return;
 let dim=out(ramp(t,.255,.338))*(1-out(ramp(t,1.196,1.318)));
 withA(c,dim*.6,()=>rect(c,0,0,W,H,'#050911'));
 sweepOuter(c,t);
 const field=out(ramp(t,.733,.899))*(1-sm(ramp(t,1.072,1.252)));
 if(t<1.282){
  let y=0,sc=1,alpha=1;
  if(t<.365)y=mix(542,0,out(ramp(t,.266,.365)));
  if(t>1.164){const q=ramp(t,1.164,1.281);sc=mix(1.0,.26,sm(q));alpha=1-ramp(q,.7,1);if(q<.26)sc+=.045*Math.sin(q/.26*Math.PI)}
  withA(c,alpha,()=>{
   c.save();c.translate(640,293+y);c.scale(sc,sc);c.translate(-640,-293);
   c.shadowBlur=28;c.shadowColor=field>0.25?'#4ce8ff80':'#0009';c.shadowOffsetY=6;
   rr(c,266,86,747,415,30,'#eaf1f3');c.shadowBlur=0;c.shadowOffsetY=0;
   rr(c,266,85,747,415,30,g(c,264,85,1000,503,[[0,'#f5fbff'],[.64,'#e9eef1'],[1,'#e2eaeb']]),'#cfdee4',3);
   rr(c,277,94,723,395,25,null,'#ffffffa8',2);
   rr(c,305,105,640,376,3,'#17242a','#95a9af',1.2);
   rr(c,281,252,7,83,4,g(c,281,250,289,335,[[0,'#ecf8fd'],[.43,'#a8cddd'],[1,'#eef8fb']]),'#f9fdff',1);
   ell(c,977,292,18,18,'#f1f7f9','#b9dce7',2);ell(c,977,292,13.3,13.3,null,'#f8ffff',2);
   c.save();c.beginPath();c.rect(309,110,631,366);c.clip();
   const light=sm(ramp(t,.821,.924));
   rect(c,309,110,631,366,g(c,335,99,753,502,[[0,'#a65246'],[.47,'#b85440'],[1,'#ff623f']]));
   withA(c,light,()=>rect(c,309,110,631,366,g(c,330,111,704,477,[[0,'#9bcbe8'],[.4,'#c2e2ee'],[1,'#fbf2f3']])));
   sweepTileField(c,t,t>=m.complete);
   if(t>.475&&t<.89){
    danger(c,854,167,49,Math.sin(Math.PI*ramp(t,.475,.91))*.82);
    danger(c,687,168,37,Math.sin(Math.PI*ramp(t,.69,.9))*.62);
    danger(c,349,346,36,Math.sin(Math.PI*ramp(t,.773,.919))*.68);
   }
   let loaded=out(ramp(t,.861,.932)),loading=1-loaded;
   withA(c,loading,()=>{
    rect(c,505,148,270,265,rad(c,640,274,134,'#ffba6b80'));
    const flick=.76+.20*Math.sin(t*36);
    sigma(c,640,275,106,light>.4?'#f4faffaa':'#ffc0859f',light>.4?'#fff6ff':'rgba(255,243,170,'+flick+')');
    txt(c,'加载中'+'·'.repeat(2+((Math.floor(t*21))%5)),640,411,28,'#ffe352','center',900)
   });
   withA(c,loaded,()=>{
    ell(c,637,273,113,108,null,'#8af7f6c5',9);ell(c,637,273,101,98,null,'#dcfff585',2.6);
    if(opts.mascot!==false){
      const pop=mix(.93,1.04,EasePop(ramp(t,.896,.981)));
      const sprite=opts.mascotImage;
      if(sprite && (sprite.naturalWidth??sprite.width)>0 && (sprite.naturalHeight??sprite.height)>0){
       c.save();c.translate(640,250);c.scale(pop,pop);c.imageSmoothingEnabled=true;c.imageSmoothingQuality='high';
       c.drawImage(sprite,-118.68,-125.99,242.27,254.80);c.restore();
      }else chibi(c,542,136,pop);
    }
    else sigma(c,640,263,77,'#b3f4ffbf','#f4ffff');
    const pulse=1+.06*Math.sin(10*(t-.927))*Math.exp(-(t-.927)*21);
    c.save();c.translate(632,412);c.scale(pulse,pulse);
    c.shadowBlur=5;c.shadowColor='#11ddfb';txt(c,'完成!',0,1,27,'#086dca','center',900);c.restore();
   });
   const ff=1-Math.abs(2*ramp(t,.853,.933)-1);
   withA(c,ff*.83,()=>{
    rect(c,502,233,295,197,rad(c,635,326,153,'#b7ffffde'));
    line(c,524,369,739,369,'#afffff',3.5);
   });
   // Initial progress dial is intentionally not present; this is the in-game rapid sweep.
   c.restore();c.restore();
  });
 }
 const q=ramp(t,1.208,1.68);
 if(q>0&&q<1){
  // After the tablet, a small residual light moves left to right on the host.
  withA(c,Math.sin(q*Math.PI)*.62,()=>{
   const x=mix(380,875,out(q)),y=291;rect(c,x-115,y-46,230,92,rad(c,x,y,115,'#28eafff5'));
   line(c,x-88,y,x+42,y,'#98ffff',3);cross(c,x,y,12,'#efffff',2);
  });
 }
}
function EasePop(t){t=clip(t);return 1+2.1*(t-1)**3+1.1*(t-1)**2}
function draw(ctx,id,t,opts={}){
 if(!Object.prototype.hasOwnProperty.call(timelines,id))throw new RangeError('Unknown motion '+id);
 if(!Number.isFinite(t))throw new TypeError('Time must be finite');
 const w=opts.width??ctx.canvas.width,h=opts.height??ctx.canvas.height;
 if(!(w>0&&h>0))throw new RangeError('Output is empty');
 ctx.save();
 if(opts.clear!==false)ctx.clearRect(0,0,w,h);
 let a=w/W,b=h/H;
 if(opts.fit==='contain'||opts.fit==='cover'){const s=(opts.fit==='contain'?Math.min:Math.max)(a,b);ctx.translate((w-W*s)/2,(h-H*s)/2);a=b=s}
 ctx.scale(a,b);
 if(id==='sweep')sweep(ctx,t,opts);else curtain(ctx,id,t,opts);
 ctx.restore();
}
function prefersReducedMotion(){try{return typeof matchMedia==='function'&&matchMedia('(prefers-reduced-motion: reduce)').matches}catch(e){return false}}
function play(ctx,id,opts={}){
 if(!Object.prototype.hasOwnProperty.call(timelines,id))throw new RangeError('Unknown motion '+id);
 const m=timelines[id],speed=opts.speed===undefined?1:opts.speed;
 if(!Number.isFinite(speed)||speed<=0)throw new RangeError('Speed must be positive');
 if(opts.reducedMotion!==false&&prefersReducedMotion()){
  // Skip the performance and leave the host UI as it is.
  return {cancel:()=>{},finished:Promise.resolve('reduced')};
 }
 let start=null,raf=0,swapped=false,active=true,holding=false,held=0,last=null;
 let resolve,reject;const finished=new Promise((a,b)=>{resolve=a;reject=b});
 function stop(status){if(!active)return;active=false;cancelAnimationFrame(raf);draw(ctx,id,m.duration,opts);resolve(status)}
 function tick(now){
  if(!active)return;
  if(start===null)start=now;
  if(holding&&last!==null)held+=now-last;
  last=now;
  let t=(now-start-held)*speed/1000;
  if(!swapped&&m.covered!==undefined&&t>=m.covered){
    swapped=true;
    try{
     const result=opts.onCovered?.();
     if(result&&typeof result.then==='function'){holding=true;result.then(()=>{holding=false;},e=>{if(!active)return;active=false;cancelAnimationFrame(raf);draw(ctx,id,m.duration,opts);reject(e);})}
    }catch(e){active=false;draw(ctx,id,m.duration,opts);reject(e);return;}
  }
  if(holding)t=Math.min(t,m.reveal-.02);
  if(t>=m.duration){stop('complete');return;}
  draw(ctx,id,t,opts);raf=requestAnimationFrame(tick);
 }
 raf=requestAnimationFrame(tick);
 return {cancel:()=>stop('cancelled'),finished};
}
return Object.freeze({VERSION:'0.8.0',W,H,timelines,draw,play,prefersReducedMotion});
});
