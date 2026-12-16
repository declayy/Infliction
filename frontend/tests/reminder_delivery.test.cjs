const test=require('node:test');
const assert=require('node:assert/strict');
const {deliverReminders}=require('../reminder_delivery.cjs');
test('acknowledges only successful notifications from the correct backend',async()=>{
  const calls=[];
  const fetchRequest=async(url,options)=>{
    calls.push({url,body:JSON.parse(options.body)});
    return {ok:true,headers:{get:()=> 'token'},json:async()=>url.endsWith('claim')
      ? {items:[{id:'one',lease:'lease',text:'hello'},{id:'two',lease:'other',text:'fail'}]}:{ok:true}};
  };
  await deliverReminders({url:'http://local',token:'token',fetchRequest,notify:text=>text==='hello'});
  assert.equal(calls.length,2);
  assert.deepEqual(calls[1].body,{id:'one',lease:'lease'});
});
test('rejects a different backend before notifying',async()=>{
  await assert.rejects(deliverReminders({url:'http://local',token:'expected',
    fetchRequest:async()=>({ok:true,headers:{get:()=> 'wrong'}}),notify:()=>assert.fail()}));
});
