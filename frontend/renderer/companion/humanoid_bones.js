const names = {
  hips:['hips','hip','pelvis'], spine:['spine'], chest:['chest','spine1'],
  upperChest:['upperchest','spine2'], neck:['neck'], head:['head'],
};
for (const side of ['left', 'right']) {
  const aliases = {
    Shoulder:['shoulder','collar'], UpperArm:['upperarm','arm'], LowerArm:['lowerarm','forearm'],
    Hand:['hand'], UpperLeg:['upperleg','upleg','thigh'], LowerLeg:['lowerleg','leg','calf'],
    Foot:['foot'], Toes:['toes','toebase'],
  };
  for (const [part, suffixes] of Object.entries(aliases)) names[side + part] = suffixes.map(suffix => side + suffix);
  for (const finger of ['Thumb','Index','Middle','Ring','Little']) {
    const joints = finger === 'Thumb' ? ['Metacarpal','Proximal','Distal'] : ['Proximal','Intermediate','Distal'];
    joints.forEach((joint,index) => {
      const part=finger+joint;
      names[side+part]=[side+part, side+'hand'+finger+(index+1), side+finger+(index+1)];
      if (finger==='Little') names[side+part].push(side+'pinky'+joint,side+'handpinky'+(index+1));
    });
  }
}
const lookup = new Map(Object.entries(names).flatMap(([canonical, aliases]) => aliases.map(alias => [alias.toLowerCase(), canonical])));

export function canonicalBoneName(name) {
  let key = String(name || '').toLowerCase().replace(/[^a-z0-9]/g, '');
  key = key.replace(/^mixamorig\d*/, '').replace(/^jbip([clr])/, (_, side) => ({ c:'', l:'left', r:'right' })[side]);
  return lookup.get(key) || null;
}
