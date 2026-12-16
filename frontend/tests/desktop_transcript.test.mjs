import test from 'node:test';
import assert from 'node:assert/strict';
import {Window} from 'happy-dom';
import {createDesktopTranscript} from '../renderer/companion/desktop_transcript.js';
function fixture() {
  const win=new Window(),doc=win.document;
  doc.body.innerHTML='<div id="root"><button id="companionTranscriptToggle"></button><div id="companionTranscript" hidden><span id="companionTranscriptStatus"></span><button id="companionTranscriptPin"></button><button id="companionTranscriptStop" hidden></button><button id="companionTranscriptClose"></button><div id="companionTranscriptText"></div></div></div>';
  const timers=new Map();let n=0,stopped=0;
  win.setTimeout=fn=>{timers.set(++n,fn);return n;};
  win.clearTimeout=id=>timers.delete(id);
  const api=createDesktopTranscript(doc.querySelector('#root'),{onStop:()=>stopped++});
  const el=id=>doc.querySelector('#companionTranscript'+id);
  return {api,el,timers,stopped:()=>stopped,win};
}
test('desktop response streams as text, can be stopped and reopened',()=>{
  const {api,el,timers,stopped,win}=fixture();
  api.begin();assert.equal(el('' ).hidden,false);assert.equal(el('Stop').hidden,false);
  api.update('<script>text</script>');assert.equal(el('Text').textContent,'<script>text</script>');
  assert.equal(el('Text').children.length,0);
  el('Stop').click();assert.equal(stopped(),1);
  api.finish();assert.equal(el('Stop').hidden,true);assert.equal(timers.size,1);
  [...timers.values()][0]();assert.equal(el('').hidden,true);
  el('Toggle').click();assert.equal(el('').hidden,false);
  el('Close').click();assert.equal(el('').hidden,true);
  api.destroy();win.close();
});
test('pin keeps response visible and errors are reported',()=>{
  const {api,el,timers,win}=fixture();
  api.begin();el('Pin').click();api.finish('Verbindung fehlgeschlagen');
  assert.equal(el('Pin').getAttribute('aria-pressed'),'true');
  assert.equal(el('Status').textContent,'Verbindung fehlgeschlagen');assert.equal(timers.size,0);
  el('Pin').click();api.finish();assert.equal(timers.size,1);
  api.destroy();win.close();
});
