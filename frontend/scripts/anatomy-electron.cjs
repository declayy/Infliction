const {app,BrowserWindow}=require('electron');
app.whenReady().then(async()=>{
 if(process.env.INFLICTION_OFFLINE_SMOKE==='1') require('electron').session.defaultSession.webRequest.onBeforeRequest((details,callback)=>{const u=new URL(details.url);callback({cancel:['http:','https:'].includes(u.protocol)&&u.hostname!=='127.0.0.1'});});
 const win=new BrowserWindow({show:false,webPreferences:{backgroundThrottling:false}});
 await win.loadURL('http://127.0.0.1:18761/test');
 const timer=setInterval(async()=>{
  const text=await win.webContents.executeJavaScript('document.body.innerText').catch(()=> '');
  if(text.startsWith('ANATOMY_')){console.log(text);clearInterval(timer);app.exit(text.startsWith("ANATOMY_OK") ? 0 : 1);}
 },500);
 setTimeout(()=>{console.error('ANATOMY_TIMEOUT');app.exit(1);},120000).unref();
});
