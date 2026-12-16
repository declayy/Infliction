import * as THREE from './js/three.module.js';

// Position-based cloth for the generated skirt grid. The render mesh stays skinned.
export function createClothSimulation(mesh,getBone,{rows=12,sides=48}={}) {
  const geo=mesh.geometry, pos=geo.attributes.position;
  if(pos.count!==(rows+1)*(sides+1)) throw Error('Ungültiges Stoffraster.');
  const rest=Float32Array.from(pos.array), count=pos.count;
  const points=Array.from({length:count},()=>new THREE.Vector3());
  const previous=points.map(()=>new THREE.Vector3()), targets=points.map(()=>new THREE.Vector3());
  const edges=[], capsules=[];
  const id=(r,c)=>r*(sides+1)+c;
  const add=(a,b)=>edges.push({a,b,length:0});
  for(let r=0;r<=rows;r++) for(let c=0;c<=sides;c++) {
    if(c<sides) add(id(r,c),id(r,c+1));
    if(r<rows) {
      add(id(r,c),id(r+1,c));
      if(c<sides){add(id(r,c),id(r+1,c+1));add(id(r,c+1),id(r+1,c));}
    }
    if(r+2<=rows) add(id(r,c),id(r+2,c));
    if(c===sides) add(id(r,0),id(r,sides));
  }
  const bonePairs=[['leftUpperLeg','leftLowerLeg',.23],['rightUpperLeg','rightLowerLeg',.23],
    ['leftLowerLeg','leftFoot',.15],['rightLowerLeg','rightFoot',.15],['leftUpperLeg','rightUpperLeg',.27]];
  for(const [a,b,r] of bonePairs) {
    const first=getBone(a),second=getBone(b);
    if(first&&second) capsules.push({first,second,r,a:new THREE.Vector3(),b:new THREE.Vector3(),radius:0});
  }
  const scratch=new THREE.Vector3(), delta=new THREE.Vector3(), axis=new THREE.Vector3();
  const matrix=new THREE.Matrix4(), term=new THREE.Matrix4(), inverseWorld=new THREE.Matrix4();
  const si=geo.attributes.skinIndex, sw=geo.attributes.skinWeight;
  let initialized=false;
  function targetPositions() {
    for(let i=0;i<count;i++) {
      scratch.fromArray(rest,i*3);
      mesh.applyBoneTransform(i,scratch);
      targets[i].copy(scratch).applyMatrix4(mesh.matrixWorld);
    }
  }
  function initialize() {
    targetPositions();
    for(let i=0;i<count;i++){points[i].copy(targets[i]);previous[i].copy(targets[i]);}
    for(const edge of edges) edge.length=targets[edge.a].distanceTo(targets[edge.b]);
    initialized=true;
  }
  function update(dt) {
    if(!(dt>0)||mesh.geometry!==geo) return;
    if(!initialized) initialize(); else targetPositions();
    // Teleports and avatar switches should not launch the garment.
    if(points[0].distanceToSquared(targets[0])>0.25) initialize();
    for(const c of capsules) {
      c.first.getWorldPosition(c.a);c.second.getWorldPosition(c.b);
      c.radius=c.a.distanceTo(c.b)*c.r;
    }
    const step=Math.min(dt,1/30)/2;
    for(let sub=0;sub<2;sub++) {
      for(let i=0;i<count;i++) {
        const row=Math.floor(i/(sides+1));
        if(row===0){points[i].copy(targets[i]);previous[i].copy(targets[i]);continue;}
        scratch.copy(points[i]).sub(previous[i]).multiplyScalar(Math.exp(-4*step));
        previous[i].copy(points[i]);points[i].add(scratch);
        points[i].y-=9.81*step*step;
        points[i].lerp(targets[i],Math.max(.015,.16*(1-row/rows)));
      }
      for(let iteration=0;iteration<4;iteration++) {
        for(const e of edges) {
          delta.copy(points[e.b]).sub(points[e.a]);
          const distance=delta.length();
          if(distance<1e-8) continue;
          const pinA=e.a<=sides,pinB=e.b<=sides;
          if(pinA&&pinB) continue;
          delta.multiplyScalar((distance-e.length)/distance/(pinA||pinB?1:2));
          if(!pinA) points[e.a].add(delta);
          if(!pinB) points[e.b].sub(delta);
        }
        for(let i=sides+1;i<count;i++) for(const c of capsules) {
          axis.copy(c.b).sub(c.a);
          const length=axis.lengthSq();
          const t=length>1e-8?Math.max(0,Math.min(1,delta.copy(points[i]).sub(c.a).dot(axis)/length)):0;
          scratch.copy(c.a).addScaledVector(axis,t);
          delta.copy(points[i]).sub(scratch);
          const d=delta.length();
          if(d<c.radius && d>1e-7) points[i].addScaledVector(delta,(c.radius-d)/d);
        }
      }
    }
    inverseWorld.copy(mesh.matrixWorld).invert();
    for(let i=0;i<count;i++) {
      // Invert the blended skin transform to preserve the normal skinned draw path.
      matrix.elements.fill(0);
      for(let j=0;j<4;j++) {
        const weight=sw.getComponent(i,j);
        if(!weight) continue;
        const bone=si.getComponent(i,j);
        term.multiplyMatrices(mesh.skeleton.bones[bone].matrixWorld,mesh.skeleton.boneInverses[bone]);
        for(let k=0;k<16;k++) matrix.elements[k]+=term.elements[k]*weight;
      }
      matrix.premultiply(mesh.bindMatrixInverse).multiply(mesh.bindMatrix);
      if(Math.abs(matrix.determinant())<1e-9) continue;
      scratch.copy(points[i]).applyMatrix4(inverseWorld).applyMatrix4(matrix.invert());
      pos.setXYZ(i,scratch.x,scratch.y,scratch.z);
    }
    pos.needsUpdate=true;geo.computeVertexNormals();
  }
  function reset() {
    pos.array.set(rest);pos.needsUpdate=true;geo.computeVertexNormals();initialized=false;
  }
  return {update,reset};
}
