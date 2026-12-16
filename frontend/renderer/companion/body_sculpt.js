// Coordinates are measured in shoulder widths in the skeleton's bind space.
export const SCULPT_REGIONS = ['waist','abdomen','chest','hips','glutes','shoulders','neck',
  'jaw','cheeks','nose','lips','brow','ears',
  'leftUpperArm','rightUpperArm','leftForearm','rightForearm','leftThigh','rightThigh',
  'leftCalf','rightCalf','leftHand','rightHand','leftFoot','rightFoot'];
export const FACE_REGIONS = ['jaw','cheeks','nose','lips','brow','ears'];
const torso = new Set(['waist','abdomen','chest','hips','glutes','shoulders','neck',...FACE_REGIONS]);
const fields = new Set(['width','depth','front','back','thickness']);
export function updateSculpt(current, patch) {
  if (!patch || typeof patch !== 'object' || Array.isArray(patch)) return null;
  if (patch.reset === true && Object.keys(patch).length === 1) return {};
  const regions = patch.regions;
  if (!regions || typeof regions !== 'object' || Array.isArray(regions) || Object.keys(patch).length !== 1) return null;
  const next = structuredClone(current || {});
  for (const [region,values] of Object.entries(regions)) {
    if (!SCULPT_REGIONS.includes(region) || !values || typeof values !== 'object' || Array.isArray(values)) return null;
    for (const [field,value] of Object.entries(values)) {
      if (!fields.has(field) || !Number.isFinite(value) || value < -1 || value > 1 ||
          (torso.has(region) ? field === 'thickness' : field !== 'thickness')) return null;
    }
    next[region] = {...next[region], ...values};
  }
  return next;
}
const mix = (a,b,t) => a.map((v,i) => v+(b[i]-v)*t);
const sub = (a,b) => a.map((v,i) => v-b[i]);
const dot = (a,b) => a.reduce((n,v,i) => n+v*b[i],0);
const length = a => Math.hypot(...a);
const range = values => values.reduce(([min,max],v) => [Math.min(min,v),Math.max(max,v)], [Infinity,-Infinity]);
const unit = a => a.map(v => v/length(a));
const cross = (a,b) => [a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]];
const smooth = x => { x=Math.max(0,Math.min(1,x)); return x*x*(3-2*x); };

// Landmarks are bind-space positions keyed by VRM humanoid bone names.
export function createSculptField(bones, settings) {
  const {hips,head,leftUpperArm,rightUpperArm} = bones;
  if (![hips,head,leftUpperArm,rightUpperArm].every(Boolean)) return null;
  const shoulderSpan = length(sub(leftUpperArm,rightUpperArm));
  if (!(shoulderSpan > 1e-5)) return null;
  // Some rigs place upper-arm joints near the neck. Use torso length to
  // stabilize the region scale when those joints are unusually close.
  const span = Math.max(shoulderSpan, length(sub(head,hips)) * .65);
  const x = unit(sub(leftUpperArm,rightUpperArm)), up = unit(sub(head,hips));
  const z = unit(cross(x,up)), y = unit(cross(z,x));
  if (![...x,...y,...z].every(Number.isFinite)) return null;
  const toLocal = p => { const d=sub(p,hips); return [dot(d,x)/span,dot(d,y)/span,dot(d,z)/span]; };
  const toWorldDelta = d => x.map((_,i) => span*(x[i]*d[0]+y[i]*d[1]+z[i]*d[2]));
  const b = Object.fromEntries(Object.entries(bones).filter(([,v])=>v).map(([k,v])=>[k,toLocal(v)]));
  for (const side of ['left','right']) {
    const hand=b[side+'Hand'], elbow=b[side+'LowerArm'], foot=b[side+'Foot'];
    if (hand && elbow && !b[side+'MiddleProximal']) b[side+'MiddleProximal'] = mix(elbow,hand,1.4);
    if (foot && !b[side+'Toes']) b[side+'Toes'] = [foot[0],foot[1]-.06,foot[2]+.4];
  }
  const shoulderY = (b.leftUpperArm[1]+b.rightUpperArm[1])/2;
  const definitions = {
    waist:[mix(b.hips,b.chest || b.head,.48),[.65,.25,.48]],
    abdomen:[mix(b.hips,b.chest || b.head,.25),[.65,.27,.5]],
    chest:[b.chest || mix(b.hips,b.head,.65),[.75,.34,.55]],
    hips:[b.hips,[.78,.3,.58]], glutes:[[0,-.08,-.24],[.72,.27,.43]],
    shoulders:[[0,shoulderY,0],[1.12,.25,.48]],
    neck:[b.neck || mix(b.hips,b.head,.86),[.27,.23,.27]],
  };
  const segments = {
    leftUpperArm:['leftUpperArm','leftLowerArm'],rightUpperArm:['rightUpperArm','rightLowerArm'],
    leftForearm:['leftLowerArm','leftHand'],rightForearm:['rightLowerArm','rightHand'],
    leftThigh:['leftUpperLeg','leftLowerLeg'],rightThigh:['rightUpperLeg','rightLowerLeg'],
    leftCalf:['leftLowerLeg','leftFoot'],rightCalf:['rightLowerLeg','rightFoot'],
    leftHand:['leftHand','leftMiddleProximal'],rightHand:['rightHand','rightMiddleProximal'],
    leftFoot:['leftFoot','leftToes'],rightFoot:['rightFoot','rightToes'],
  };
  return point => {
    const p = toLocal(point), delta = [0,0,0];
    for (const [region,v] of Object.entries(settings)) {
      if (definitions[region]) {
        const [center,r] = definitions[region], d=sub(p,center);
        const distance = Math.hypot(...d.map((n,i)=>n/r[i]));
        const w = 1-smooth(distance);
        delta[0] += d[0]*(v.width || 0)*.35*w;
        delta[2] += (d[2]*(v.depth || 0)*.35 + (v.front || 0)*r[2]*.22*smooth(d[2]/r[2]*2)
          - (v.back || 0)*r[2]*.22*smooth(-d[2]/r[2]*2))*w;
      } else if (segments[region]) {
        const [a,c] = segments[region].map(k=>b[k]);
        if (!a || !c) continue;
        const axis=sub(c,a), size=length(axis);
        if (size < 1e-5) continue;
        const t=dot(sub(p,a),axis)/(size*size);
        if (t <= 0 || t >= 1) continue;
        const radial=sub(p,mix(a,c,t)), radius=size*.42;
        const w=(1-smooth(length(radial)/radius))*smooth(t*5)*smooth((1-t)*5);
        for (let i=0;i<3;i++) delta[i] += radial[i]*(v.thickness || 0)*.5*w;
      }
    }
    const d = toWorldDelta(delta);
    return point.map((v,i)=>v+d[i]);
  };
}

// Face bounds are measured from the skin mesh in bind space. Local coordinates
// follow the skeleton, so rotated source rigs retain the same facial controls.
export function createFaceSculptField(bones, points, settings) {
  const {hips,head,leftUpperArm,rightUpperArm} = bones;
  if (!hips || !head || !leftUpperArm || !rightUpperArm || !points.length) return null;
  const x = unit(sub(leftUpperArm,rightUpperArm)), up = unit(sub(head,hips));
  const z = unit(cross(x,up)), y = unit(cross(z,x));
  if (![...x,...y,...z].every(Number.isFinite)) return null;
  const project = p => [dot(p,x),dot(p,y),dot(p,z)];
  const bounds = [[Infinity,Infinity,Infinity],[-Infinity,-Infinity,-Infinity]];
  for (const point of points) project(point).forEach((v,i) => {
    bounds[0][i]=Math.min(bounds[0][i],v); bounds[1][i]=Math.max(bounds[1][i],v);
  });
  const [min,max] = bounds, size = sub(max,min);
  if (size.some(v => !Number.isFinite(v) || v < 1e-5)) return null;
  const centerX = (min[0]+max[0])/2;
  const definitions = {
    jaw:[[0,.16,.55],[.52,.23,.6]], cheeks:[[0,.45,.72],[.58,.22,.52]],
    nose:[[0,.47,.94],[.20,.25,.38]], lips:[[0,.27,.87],[.31,.16,.38]],
    brow:[[0,.72,.76],[.58,.19,.5]], ears:[[0,.45,.45],[.72,.35,.56]],
  };
  return point => {
    const raw=project(point), p=[(raw[0]-centerX)/size[0],(raw[1]-min[1])/size[1],(raw[2]-min[2])/size[2]];
    const d=[0,0,0];
    for (const [region,v] of Object.entries(settings)) {
      if (!definitions[region]) continue;
      const [c,r]=definitions[region];
      // Ears act at the sides, cheeks on either side of the nose.
      const side = region === 'ears' || region === 'cheeks';
      for (const sign of side ? [-1,1] : [1]) {
        const center = [...c];
        if (side) center[0] = sign * (region === 'ears' ? .48 : .27);
        const offset=sub(p,center), w=1-smooth(Math.hypot(...offset.map((n,i)=>n/r[i])));
        d[0] += offset[0]*(v.width || 0)*.4*w;
        if (side) d[0] += sign*(v.width || 0)*r[0]*.15*w;
        d[2] += (offset[2]*(v.depth || 0)*.4 + (v.front || 0)*r[2]*.25
          - (v.back || 0)*r[2]*.25)*w;
      }
    }
    return point.map((v,i) => v+x[i]*d[0]*size[0]+z[i]*d[2]*size[2]);
  };
}

// Measure the current mesh directly. This also works for stylized avatars
// that a photographic landmark detector cannot recognize.
export function measureSculptGeometry(bones, bodyPoints, facePoints) {
  const {hips,head,leftUpperArm,rightUpperArm} = bones || {};
  if (!hips || !head || !leftUpperArm || !rightUpperArm) return {};
  const x=unit(sub(leftUpperArm,rightUpperArm)), up=unit(sub(head,hips));
  const z=unit(cross(x,up)), y=unit(cross(z,x));
  if (![...x,...y,...z].every(Number.isFinite)) return {};
  const project=p=>[dot(sub(p,hips),x),dot(sub(p,hips),y),dot(sub(p,hips),z)];
  const b=Object.fromEntries(Object.entries(bones).filter(([,p])=>p).map(([k,p])=>[k,project(p)]));
  const shoulder=mix(b.leftUpperArm,b.rightUpperArm,.5), torso=length(shoulder);
  if (torso<1e-5) return {};
  const points=bodyPoints.map(project), result={};
  for (const [region,t] of [['chest',.23],['waist',.62],['hips',.94]]) {
    const cy=shoulder[1]*(1-t), cx=shoulder[0]*(1-t);
    const row=points.filter(p=>Math.abs(p[1]-cy)<torso*.045 && Math.abs(p[0]-cx)<torso*.8);
    const xs=row.map(p=>p[0]);
    if (xs.length>=8) { const [lo,hi]=range(xs); result[region+'Width']=(hi-lo)/torso; }
    // Sample the central torso to avoid including outstretched arms in depth.
    const zs=row.filter(p=>Math.abs(p[0]-cx)<torso*.18).map(p=>p[2]);
    if (zs.length>=8) { const [lo,hi]=range(zs); if (hi>lo) result[region+'Depth']=(hi-lo)/torso; }
  }
  for (const side of ['left','right']) for (const [part,a,c] of [
    ['UpperArm','UpperArm','LowerArm'],['Forearm','LowerArm','Hand'],
    ['Thigh','UpperLeg','LowerLeg'],['Calf','LowerLeg','Foot']]) {
    const start=b[side+a], end=b[side+c];
    if (!start || !end) continue;
    const dx=end[0]-start[0], dy=end[1]-start[1], length2=dx*dx+dy*dy;
    if (length2<1e-6) continue;
    const size=Math.sqrt(length2), offsets=[];
    for (const p of points) {
      const t=((p[0]-start[0])*dx+(p[1]-start[1])*dy)/length2;
      const offset=(-(p[0]-start[0])*dy+(p[1]-start[1])*dx)/size;
      if (Math.abs(t-.5)<.1 && Math.abs(offset)<size*.42) offsets.push(offset);
    }
    if (offsets.length>=8) { const [lo,hi]=range(offsets); result[side+part+'Thickness']=(hi-lo)/torso; }
  }
  if (facePoints.length) {
    const face=facePoints.map(project);
    const bounds=[0,1,2].map(i=>range(face.map(p=>p[i])));
    const min=bounds.map(v=>v[0]), max=bounds.map(v=>v[1]);
    const size=sub(max,min), cx=(min[0]+max[0])/2;
    if (size.every(v=>v>1e-5)) {
      result.cheeksWidth=size[0]/size[1];
      const frontAt=t=>{
        const row=face.filter(p=>Math.abs(p[1]-(min[1]+size[1]*t))<size[1]*.035 && Math.abs(p[0]-cx)<size[0]*.1);
        return row.length>=4 ? range(row.map(p=>p[2]))[1] : null;
      };
      const forehead=frontAt(.85), chin=frontAt(.1), nose=frontAt(.47), lips=frontAt(.27);
      if(forehead!==null && chin!==null && nose!==null && lips!==null) {
        const baseline=t=>chin+(forehead-chin)*(t-.1)/.75;
        result.noseProjection=(nose-baseline(.47))/size[1];
        result.lipsProjection=(lips-baseline(.27))/size[1];
        result.chinProjection=(chin-(forehead+(lips-forehead)*(.1-.85)/(.27-.85)))/size[1];
      }
      for (const [key,t,limit] of [['noseWidth',.47,.22],['lipsWidth',.27,.33]]) {
        const row=face.filter(p=>Math.abs(p[1]-(min[1]+size[1]*t))<size[1]*.035 && Math.abs(p[0]-cx)<size[0]*limit);
        if (row.length<8) continue;
        const front=range(row.map(p=>p[2]))[1];
        const ridge=row.filter(p=>p[2]>front-size[2]*.08).map(p=>p[0]);
        if (ridge.length>=4) { const [lo,hi]=range(ridge); result[key]=(hi-lo)/size[0]; }
      }
    }
  }
  return result;
}
