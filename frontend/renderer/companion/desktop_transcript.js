export function createDesktopTranscript(root,{onStop=()=>{}}={}) {
  const panel=root.querySelector('#companionTranscript');
  const body=root.querySelector('#companionTranscriptText');
  const status=root.querySelector('#companionTranscriptStatus');
  const toggle=root.querySelector('#companionTranscriptToggle');
  const pin=root.querySelector('#companionTranscriptPin');
  const stop=root.querySelector('#companionTranscriptStop');
  const close=root.querySelector('#companionTranscriptClose');
  const win=root.ownerDocument.defaultView;
  let pinned=false,hovered=false,timer=null;
  function cancelTimer(){if(timer!==null){win.clearTimeout(timer);timer=null;}}
  function open(){panel.hidden=false;toggle.setAttribute('aria-expanded','true');}
  function hide(){cancelTimer();panel.hidden=true;toggle.setAttribute('aria-expanded','false');}
  function setPinned(value){
    pinned=value;pin.setAttribute('aria-pressed',String(value));cancelTimer();
  }
  toggle.addEventListener('click',()=>panel.hidden?open():hide());
  close.addEventListener('click',hide);
  pin.addEventListener('click',()=>{setPinned(!pinned);if(pinned)open();});
  stop.addEventListener('click',()=>onStop());
  panel.addEventListener('pointerenter',()=>{hovered=true;cancelTimer();});
  panel.addEventListener('pointerleave',()=>{hovered=false;scheduleHide();});
  panel.addEventListener('focusin',cancelTimer);
  panel.addEventListener('focusout',()=>win.setTimeout(scheduleHide,0));
  panel.addEventListener('keydown',event=>{
    if(event.key==='Escape'){hide();toggle.focus();event.stopPropagation();}
  });
  function scheduleHide(){
    cancelTimer();
    if(!pinned&&!hovered&&stop.hidden&&!panel.hidden&&!panel.contains(root.ownerDocument.activeElement))timer=win.setTimeout(hide,15000);
  }
  return {
    status(text){status.textContent=String(text||'Bereit').slice(0,200);},
    begin(){cancelTimer();body.textContent='';stop.hidden=false;status.textContent='Antwort wird erstellt …';open();},
    update(text){
      cancelTimer();body.textContent=String(text||'').slice(-12000);
      if(!panel.hidden&&body.scrollHeight-body.scrollTop-body.clientHeight<80)body.scrollTop=body.scrollHeight;
    },
    finish(error){
      stop.hidden=true;status.textContent=error?String(error).slice(0,200):'Bereit';
      scheduleHide();
    },
    destroy(){cancelTimer();}
  };
}
