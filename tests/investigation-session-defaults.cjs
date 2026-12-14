const fs=require('node:fs');
const path=require('node:path');
const assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..');
const {transformSync}=require(path.join(root,'frontend/node_modules/esbuild'));
(async()=>{
 const source=fs.readFileSync(path.join(root,'frontend/src/investigationSession.ts'),'utf8');
 const {code}=transformSync(source,{loader:'ts',format:'esm'});
 const {normalizeInvestigation:normalize}=await import('data:text/javascript;base64,'+Buffer.from(code).toString('base64'));
 const minimal=normalize({id:'legacy',revision:4,data:{topic:'主题'}});
 assert.deepEqual(minimal.data,{topic:'主题',goal:'quick_write',section_id:null,file_ids:[]});
 assert.deepEqual(minimal.tasks,[]);assert.equal(minimal.id,'legacy');assert.equal(minimal.revision,4);
 const explicit={id:'current',revision:2,data:{topic:'完整会话',goal:'full_article',section_id:'s1',file_ids:['f1'],extra:'保留'},tasks:[{id:'task1'}]};
 const result=normalize(explicit);assert.deepEqual(result,explicit);assert.notEqual(result,explicit);assert.notEqual(result.data,explicit.data);
 for(const file_ids of [null,undefined,'bad',{}])assert.deepEqual(normalize({data:{file_ids}}).data.file_ids,[]);
 for(const data of [null,undefined,[],17])assert.deepEqual(normalize({data}).data,{topic:'',goal:'quick_write',section_id:null,file_ids:[]});
 assert.deepEqual(normalize({data:{topic:'主题'},tasks:{bad:true}}).tasks,[]);
 console.log('5 frontend investigation normalization checks passed');
})().catch(error=>{console.error(error);process.exitCode=1;});
