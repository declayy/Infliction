const {app,BrowserWindow}=require('electron');
app.whenReady().then(async()=>{
 const win=new BrowserWindow({show:false,webPreferences:{backgroundThrottling:false}});
 await win.loadURL('http://127.0.0.1:18761/test');
 const timer=setInterval(async()=>{
  const text=await win.webContents.executeJavaScript('document.body.innerText').catch(()=> '');
  if(text.startsWith('ANATOMY_')){console.log(text);clearInterval(timer);app.exit(text.startsWith("ANATOMY_OK") ? 0 : 1);}
 },500);
 setTimeout(async()=>{console.error('ANATOMY_TIMEOUT '+await win.webContents.executeJavaScript('document.body.innerText'));app.exit(1);},20000).unref();
});
