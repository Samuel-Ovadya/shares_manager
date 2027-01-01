import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';

test('permission edit sends only revisioned metadata and rejects mode injection',async()=>{
  const source=readFileSync(new URL('./public/app.js',import.meta.url),'utf8');
  const html=readFileSync(new URL('./public/index.html',import.meta.url),'utf8');
  for(const id of ['create-file-mode','create-dir-mode','share-edit-file-mode','share-edit-dir-mode','share-edit-modes-save'])
    assert.ok(html.includes('id="'+id+'"'));
  const block=source.slice(source.indexOf('function validMode('),source.indexOf("el('share-edit-form').addEventListener('submit'"));
  const fields=new Map(),calls=[],notes=[];
  let click;
  const el=id=>{
    if(!fields.has(id))fields.set(id,{value:'',close(){},addEventListener(event,fn){assert.equal(event,'click');click=fn;}});
    return fields.get(id);
  };
  const target={n:{node:'node1'},s:{id:'a'.repeat(32)},record:{revision:7}};
  runInNewContext(block,{el,shareEditTarget:target,writeBusy:false,set:(...a)=>notes.push(a),window:{confirm:()=>true},
    writeFlow:fn=>fn(),operation:async m=>calls.push(JSON.parse(JSON.stringify(m)))});
  el('share-edit-file-mode').value='0777,uid=1';el('share-edit-dir-mode').value='0777';
  await click();assert.equal(calls.length,0);
  el('share-edit-file-mode').value='0766';await click();
  assert.deepEqual(calls,[{command:'set-share-modes',node:'node1',share_id:'a'.repeat(32),expected_revision:7,file_mode:'0766',dir_mode:'0777'}]);
});
