async function deliverReminders({url,token,fetchRequest=fetch,notify}) {
  const post=async(path,body)=>{
    const response=await fetchRequest(url+path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    if(!response.ok || response.headers.get('X-Infliction-Instance')!==token) throw Error('Backend identity mismatch');
    return response.json();
  };
  const {items}=await post('/api/companion/reminders/claim',{});
  for(const item of Array.isArray(items)?items:[]) {
    if(typeof item.id!=='string'||typeof item.lease!=='string'||typeof item.text!=='string') continue;
    try {
      if(await notify(item.text)) await post('/api/companion/reminders/ack',{id:item.id,lease:item.lease});
    } catch { /* Lease expires and delivery can be retried. */ }
  }
}
module.exports={deliverReminders};
