/** Isolated adapter around the pinned VideoOps Factory; no model-written code runs. */
import fs from 'node:fs/promises';
import path from 'node:path';
import {createHash} from 'node:crypto';
import {constants} from 'node:fs';
import {spawn} from 'node:child_process';
import {StringDecoder} from 'node:string_decoder';
import {pathToFileURL} from 'node:url';
import {acquireNarration,narrationInputs,regular,hash,fileBytes,jsonFile} from '../scripts/video-media.mjs';
const own=path.resolve(import.meta.dirname,'..');
const digest=v=>createHash('sha256').update(v).digest('hex');
const json=jsonFile;
const save=async(p,v)=>{await fs.writeFile(p+'.tmp',JSON.stringify(v,null,2)+'\n');await fs.rename(p+'.tmp',p);};
async function exists(p){try{await fs.access(p);return true;}catch{return false;}}
export async function command(bin,args,{cwd,log,timeout=2100000}={}){
 return new Promise((resolve,reject)=>{
  const child=spawn(bin,args,{cwd,stdio:['ignore','pipe','pipe'],detached:process.platform!=='win32'});
  const decoder=new StringDecoder('utf8');
  let output='',bytes=0,writes=Promise.resolve(),failed=false,deadline;
  const kill=signal=>{try{if(process.platform==='win32')child.kill(signal);else process.kill(-child.pid,signal);}catch{}};
  const stop=()=>{
   if(failed)return;
   failed=true;
   kill('SIGTERM');
   deadline=setTimeout(()=>kill('SIGKILL'),5000);
  };
  const timer=setTimeout(stop,timeout);
  const clear=()=>{clearTimeout(timer);clearTimeout(deadline);};
  const read=(chunk,stdout)=>{
   if(failed)return;
   bytes+=chunk.length;
   if(bytes>=8000000){stop();return;}
   if(stdout)output+=decoder.write(chunk);
   if(log)writes=writes.then(()=>failed?undefined:fs.appendFile(log,chunk)).catch(stop);
  };
  child.stdout.on('data',chunk=>read(chunk,true));
  child.stderr.on('data',chunk=>read(chunk,false));
  child.on('error',error=>{clear();reject(error);});
  child.on('close',async code=>{
   await writes;
   clear();
   if(code!==0||failed)reject(Error(`${path.basename(bin)} failed (${code}); see ${log||'command diagnostics'}`));
   else resolve(output+decoder.end());
  });
 });
}
export async function validateRequest(r){
 if(!r||!path.isAbsolute(r.workspace||'')||!path.isAbsolute(r.factoryRoot||''))throw Error('Absolute workspace and factoryRoot required');
 if(r.workspace===r.factoryRoot||r.workspace.startsWith(r.factoryRoot+path.sep))throw Error('Video workspace must be outside the pinned factory');
 if(typeof r.title!=='string'||!r.title.trim()||r.title.length>180||typeof r.objective!=='string'||!r.objective.trim()||r.objective.length>8000)throw Error('Bounded title and objective required');
 if(r.cta!==undefined&&(typeof r.cta!=='string'||!r.cta.trim()||r.cta.length>120))throw Error('CTA must contain 1–120 characters');
 if(!Number.isFinite(r.duration)||r.duration<3||r.duration>60)throw Error('Duration must be 3–60 seconds');
 if(!Array.isArray(r.facts)||!r.facts.length||r.facts.length>30||r.facts.some(f=>typeof f.text!=='string'||!f.text||f.text.length>2000||typeof f.source!=='string'||!f.source||f.source.length>2000))throw Error('Sourced facts required');
 if(!Array.isArray(r.images)||!r.images.length||r.images.length>4)throw Error('Supply 1–4 registered evidence images');
 const ids=new Set(['kujo-logo','departure-mono','narration','music']);
 for(const a of r.images){if(!/^[-a-z0-9]{1,64}$/.test(a.id)||ids.has(a.id)||typeof a.source!=='string'||!a.source)throw Error('Invalid image identity/provenance');ids.add(a.id);const b=await fileBytes(a.path,20000000);if(!(/^[a-f0-9]{64}$/.test(a.sha256))||digest(b)!==a.sha256)throw Error('Image checksum/size mismatch');if(!(b.subarray(0,8).equals(Buffer.from([137,80,78,71,13,10,26,10]))||b[0]===255&&b[1]===216&&b[2]===255))throw Error('Only PNG/JPEG evidence accepted');}
 if(r.narration?.enabled){const n=r.narration;if(!path.isAbsolute(n.mediaWorkspace||''))throw Error('Narration requires an absolute mediaWorkspace');if(n.receiptPath){await regular(n.receiptPath);}else{if(n.authorize!==true||!n.requestPath||!n.authorizationPath)throw Error('Narration needs explicit request and scoped authorization');await regular(n.requestPath);await regular(n.authorizationPath);}}
 if(r.music){await regular(r.music.path);if(typeof r.music.source!=='string'||!r.music.source||typeof r.music.rights!=='string'||!r.music.rights||await hash(r.music.path,128000000)!==r.music.sha256)throw Error('Music needs matching bytes, source and rights');}
 await narrationInputs(r.narration);return r;
}
async function requestHash(r){const inputs={...r,narrationInputs:await narrationInputs(r.narration),factoryCommit:(await command('git',['rev-parse','HEAD'],{cwd:r.factoryRoot})).trim(),overlaySha256:await hash(path.join(own,'scripts/video-static-template.mjs'))};if(r.narration?.enabled){inputs.narration={...r.narration};for(const k of ['requestPath','authorizationPath','receiptPath','audioPath'])if(r.narration[k])inputs.narration[k+'Sha256']=await hash(r.narration[k]);}return digest(JSON.stringify(inputs));}
async function bootstrap(r,job){
 const commit=(await command('git',['rev-parse','HEAD'],{cwd:r.factoryRoot})).trim();
 if((await command('git',['status','--porcelain','--untracked-files=no'],{cwd:r.factoryRoot})).trim())throw Error('Pinned VideoOps checkout has tracked changes');
 await fs.mkdir(job,{recursive:true});const tracked=(await command('git',['ls-files','-z'],{cwd:r.factoryRoot})).split('\0').filter(Boolean);const manifest=[];
 for(const file of tracked.filter(f=>/^(src\/|bin\/|assets\/|package(?:-lock)?\.json$)/.test(f))){const from=path.join(r.factoryRoot,file);await regular(from);const to=path.join(job,file);await fs.mkdir(path.dirname(to),{recursive:true});await fs.copyFile(from,to);manifest.push({path:file,sha256:await hash(from)});}
 await fs.mkdir(path.join(job,'.runtime/provider'),{recursive:true});
 for(const name of ['node_modules','.runtime/deps','.runtime/venv']){const source=path.join(r.factoryRoot,name);await fs.access(source);await fs.symlink(source,path.join(job,name),'dir');}
 const auth=path.join(r.factoryRoot,'.runtime/provider/auth.json');await fs.writeFile(path.join(job,'.runtime/provider/auth.json'),await fileBytes(auth,1024*1024),{flag:'wx',mode:0o600});
 const registry=await json(path.join(job,'assets/catalog.json'));registry.assets=registry.assets.filter(a=>['departure-mono','kujo-logo'].includes(a.id));
 for(const a of r.images){const file=a.id+(path.extname(a.path).toLowerCase()==='.jpg'?'.jpg':'.png');const source=await fileBytes(a.path,20000000);if(digest(source)!==a.sha256)throw Error('Evidence image changed before registration');await fs.writeFile(path.join(job,'assets',file),source,{flag:'wx'});registry.assets.push({id:a.id,file,kind:'image',sha256:a.sha256,source:a.source,rights:a.rights||'Source owner supplied this evidence for the authorized campaign'});}
 await save(path.join(job,'assets/catalog.json'),registry);
 await fs.rename(path.join(job,'src/template.mjs'),path.join(job,'src/template-original.mjs'));
 const wrapper=path.join(own,'scripts/video-static-template.mjs');await fs.copyFile(wrapper,path.join(job,'src/template.mjs'));
 const jobFiles=await Promise.all([...new Set([...manifest.map(f=>f.path),'src/template-original.mjs',...registry.assets.map(a=>'assets/'+a.file)])].map(async p=>({path:p,sha256:await hash(path.join(job,p))})));
 const provenance={commit,files:manifest,staticTemplateSha256:await hash(wrapper),jobFiles,description:'Pinned factory controller with registered launch assets and an explicitly hashed static template overlay'};await save(path.join(r.workspace,'factory-provenance.json'),provenance);return provenance;
}
async function probe(p){return JSON.parse(await command('ffprobe',['-v','error','-show_format','-show_streams','-of','json',p],{timeout:60000}));}
export function fitNarratedPlan(plan,speechDuration){
 if(!Number.isFinite(speechDuration)||speechDuration<=0||speechDuration>plan.duration-0.6)throw Error('Narration does not fit the visual budget');
 const frames=Math.min(Math.floor(plan.duration*30),Math.ceil((speechDuration+1.5)*30));const duration=frames/30,scale=duration/plan.duration;
 let end=0;const scenes=plan.scenes.map((scene,index)=>{const next=index===plan.scenes.length-1?frames:Math.round((scene.start+scene.duration)*scale*30);if(next<=end)throw Error('Narration fit collapsed a visual scene');const result={...scene,start:end/30,duration:(next-end)/30};end=next;return result;});
 return {plan:{...plan,duration,scenes},requestedDuration:plan.duration,duration,frames,scale,speechDuration,method:'Uniformly retime static evidence; round scene boundaries to the nearest 30fps frame. Narration remains untrimmed and unretimed.',alignment:'Closing scene placement is an editorial estimate; actual pronunciation and semantic alignment still require listening.'};
}
export function attachAudio(html,file,duration){
 if(!['launch-narration.wav','launch-audio.wav'].includes(file)||!Number.isFinite(duration)||duration<=0)throw Error('Invalid composition audio');
 const anchor='</div><script>window.__timelines';
 if(html.split(anchor).length!==2)throw Error('Unsupported composition audio insertion target');
 html=html.replace(/<audio id="launch-(?:narration|audio)"[^>]*><\/audio>/g,'');
 return html.replace(anchor,`<audio id="launch-audio" class="clip" src="assets/${file}" data-start="0" data-duration="${duration}" data-track-index="10"></audio>${anchor}`);
}
export async function exportComposition(source,destination){
 await fs.mkdir(destination,{recursive:true});await regular(path.join(source,'index.html'));await fs.copyFile(path.join(source,'index.html'),path.join(destination,'index.html'),constants.COPYFILE_EXCL);
 for(const folder of ['assets','compositions']){await fs.mkdir(path.join(destination,folder),{recursive:true});for(const name of await fs.readdir(path.join(source,folder))){if(name.startsWith('.')||!(/\.(html|js|png|jpe?g|svg|woff2?|wav)$/i.test(name)))continue;const from=path.join(source,folder,name);await regular(from);await fs.copyFile(from,path.join(destination,folder,name),constants.COPYFILE_EXCL);}}
}
async function checkComposition(job,composition,log){
 for(const action of ['lint','check']){const result=JSON.parse(await command(path.join(job,'node_modules/.bin/hyperframes'),[action,composition,'--json'],{cwd:composition,log,timeout:180000}));if(!result.ok||result.browserSkipped)throw Error('Narrated composition '+action+' failed');}
}
async function narrationText(input){
 if(!input)return null;
 const bytes=await fileBytes(input.path,2000);
 if(digest(bytes)!==input.sha256)throw Error('Narration text changed after verification');
 return new TextDecoder('utf-8',{fatal:true}).decode(bytes);
}

async function publishVideo(r,child,job,candidate,evidence){
 const exportRoot=path.join(r.workspace,'export');
 const staging=await fs.mkdtemp(path.join(r.workspace,'.video-export-'));
 try{
  const files=[];
  await fs.mkdir(path.join(staging,'evidence'));
  await fs.copyFile(candidate,path.join(staging,'launch.mp4'),constants.COPYFILE_EXCL);
  if(await hash(path.join(staging,'launch.mp4'))!==evidence.candidateSha256)
   throw Error('Candidate changed during export');
  await exportComposition(path.join(child,'production/hyperframes'),path.join(staging,'composition'));
  for(const file of evidence.files){
   if(file.path===candidate)continue;
   const label=path.relative(child,file.path).replaceAll(path.sep,'__').replaceAll('..','up');
   const target=path.join(staging,'evidence',label);
   await fs.copyFile(file.path,target,constants.COPYFILE_EXCL);
   if(await hash(target)!==file.sha256)throw Error('Video evidence changed during export');
  }
  await fs.copyFile(path.join(job,'assets/DepartureMono-LICENSE.txt'),path.join(staging,'composition/assets/DepartureMono-LICENSE.txt'),constants.COPYFILE_EXCL);
  for(const name of (await fs.readdir(staging,{recursive:true})).sort()){
   const file=path.join(staging,name);
   const info=await fs.lstat(file);
   if(info.isDirectory())continue;
   files.push({path:name,sha256:await hash(file)});
  }
  await save(path.join(staging,'manifest.json'),{schema:'kujo.product-launch.video-export/v1',
   candidateSha256:evidence.candidateSha256,duration:evidence.duration,childRunId:evidence.childRunId,
   status:'REVIEW_INCOMPLETE',files});
  const manifestDigest=await hash(path.join(staging,'manifest.json'));
  const attempts=path.join(r.workspace,'export-attempts');
  let previous;
  if(await exists(exportRoot)){
   if(!(await fs.lstat(exportRoot)).isDirectory())throw Error('Expected a plain video export directory');
   await fs.mkdir(attempts,{recursive:true});
   if(!(await fs.lstat(attempts)).isDirectory())throw Error('Expected a plain export history directory');
   previous=await fs.mkdtemp(path.join(attempts,'previous-'));
   await fs.rename(exportRoot,path.join(previous,'export'));
  }
  try{await fs.rename(staging,exportRoot);}
  catch(error){if(previous)await fs.rename(path.join(previous,'export'),exportRoot);throw error;}
  return {exportRoot,files:[...files,{path:'manifest.json',sha256:manifestDigest}]};
 } finally {
  await fs.rm(staging,{recursive:true,force:true});
 }
}

export async function runVideo(input){
 const r=await validateRequest(input);await fs.mkdir(r.workspace,{recursive:true});const lock=path.join(r.workspace,'.video-lock');let handle;
 try{handle=await fs.open(lock,'wx',0o600);}catch(error){if(error.code==='EEXIST')throw Error('Video workspace is locked; inspect the owner before retrying');throw error;}
 try{
 await handle.writeFile(String(process.pid));
 const fingerprint=await requestHash(r),marker=path.join(r.workspace,'request-fingerprint.json'),resultPath=path.join(r.workspace,'result.json');
 if(await exists(marker)){if((await json(marker)).sha256!==fingerprint)throw Error('Request changed: use a new immutable video workspace');}else await save(marker,{sha256:fingerprint});
 if(await exists(resultPath)){const result=await json(resultPath);for(const f of result.files)if(await hash(f.path)!==f.sha256)throw Error('Completed video artifact drift');return result;}
 const job=path.join(r.workspace,'factory-job'),provenancePath=path.join(r.workspace,'factory-provenance.json');const provenance=await exists(provenancePath)?await json(provenancePath):await bootstrap(r,job);
 for(const f of provenance.jobFiles)if(await hash(path.join(job,f.path))!==f.sha256)throw Error('Job source drift');
 const runs=path.join(job,'.runtime/runs');let children=await exists(runs)?await fs.readdir(runs):[];
 if(!children.length){const speechInput=(await narrationInputs(r.narration)).find(x=>x.kind==='narrationText');const narrationContext=speechInput?`\nApproved narration, supplied only as creative sequence/context and not as extra factual evidence: ${await narrationText(speechInput)}\nCoordinate the visual sequence with this narration: keep benefit and product evidence shots before the closing CTA, and reserve the final Kujo bumper for the close. Do not add captions or labels. Speech timing has not yet been measured; do not claim proposed shot timings are verified narration alignment.`:'';const brief={schema:'kujo.videoops.brief/v1',id:'launch-'+fingerprint.slice(0,12),title:r.title,request:`${r.objective}\nUse only supplied claims and evidence. Start with a concrete benefit, show actual supplied product screens, end with the Kujo bumper. No captions, scene labels or invented metrics. This stage renders silent visuals; any authorized voice is attached by the coordinator after this run.${narrationContext}`,facts:r.facts,assetIds:['departure-mono','kujo-logo',...r.images.map(a=>a.id)],width:1920,height:1080,fps:30,duration:r.duration,cta:r.cta||'Build your next factory with Kujo · kujolang.ai',audio:'silent'};await save(path.join(job,'launch-brief.json'),brief);await command(process.execPath,[path.join(job,'bin/videoops-factory.mjs'),'run',path.join(job,'launch-brief.json')],{cwd:job,log:path.join(r.workspace,'video-runner.log')});children=await fs.readdir(runs);}
 if(children.length!==1)throw Error('Expected one immutable child VideoOps run');
 const child=path.join(runs,children[0]),state=await json(path.join(child,'state.json'));await save(path.join(r.workspace,'child-run.json'),{id:state.id,workspace:child});if(state.status!=='REVIEW_INCOMPLETE')throw Error(`Child VideoOps run is ${state.status}; inspect evidence and start a new attempt`);
 let candidate=path.join(child,'output/draft.mp4'),narration=null,fit=null,finalDuration=r.duration;let silentCandidate=candidate;const output=path.join(child,'output');
 if(r.narration?.enabled||r.music){
 const inputs=[...await narrationInputs(r.narration),...(r.music?[{kind:'music',...r.music}]:[])];const generatorEvidence=path.join(output,'narration-inputs.json');const textInput=inputs.find(x=>x.kind==='narrationText');await save(generatorEvidence,{inputs,script:await narrationText(textInput),facts:r.facts,duration:r.duration,policy:'Only explicitly authorized canonical speech or registered music; preserve original; no perceptual approval'});
 const generatorReview=path.join(child,'narration-generation');await command(process.execPath,[path.join(own,'scripts/video-review.mjs'),job,generatorReview,generatorEvidence,'media-generator'],{cwd:job,log:path.join(r.workspace,'narration-generator.log')});
 }
 if(r.narration?.enabled){
 const inputs=await narrationInputs(r.narration);
 narration=await acquireNarration(r.narration,r.factoryRoot);const audioMeta=await probe(narration.audioPath);const speechDuration=Number(audioMeta.format.duration);if(!Number.isFinite(speechDuration)||speechDuration>r.duration-0.6)throw Error('Narration does not fit; revise the approved script or duration, never trim speech');
 const originalPlan=await json(path.join(child,'planning/plan.json'));fit=fitNarratedPlan(originalPlan,speechDuration);finalDuration=fit.duration;silentCandidate=path.join(output,'silent-fitted.mp4');
 const fitPath=path.join(child,'planning/narration-fit.json');const sourceHash=await hash(path.join(output,'draft.mp4'));fit.sourceVideoSha256=sourceHash;fit.sourcePlanSha256=await hash(path.join(child,'planning/plan.json'));fit.sourceNarrationSha256=narration.sha256;
 if(await exists(fitPath)){const previous=await json(fitPath);if(JSON.stringify(previous)!==JSON.stringify(fit))throw Error('Narrated fit changed during resume');}
 else await save(fitPath,fit);
 await save(path.join(child,'planning/fitted-plan.json'),fit.plan);
 await command('ffmpeg',['-y','-v','error','-i',path.join(output,'draft.mp4'),'-vf',`setpts=${fit.scale}*PTS,fps=30`,'-t',String(finalDuration),'-an','-c:v','libx264','-preset','fast','-crf','18','-pix_fmt','yuv420p','-color_range','tv','-colorspace','bt709','-color_primaries','bt709','-color_trc','bt709','-movflags','+faststart',silentCandidate],{timeout:180000});
 const {compileTemplate}=await import(pathToFileURL(path.join(job,'src/template.mjs')).href);const assets=(await json(path.join(child,'assets/registry.json'))).map((asset,index)=>({...asset,src:`assets/asset-${index}${path.extname(asset.path).toLowerCase()}`}));for(const [name,html] of Object.entries(compileTemplate(fit.plan,assets)))await fs.writeFile(path.join(child,'production/hyperframes',name),html);
 const voice=path.join(child,'assets/launch-narration.wav');await command('ffmpeg',['-y','-v','error','-i',narration.audioPath,'-af',`loudnorm=I=-16:TP=-2:LRA=11,adelay=200:all=1,apad,atrim=duration=${finalDuration}`,'-ar','48000','-ac','2',voice],{timeout:120000});
 await fs.copyFile(narration.receiptPath,path.join(output,'narration-receipt.json'));await fs.copyFile(narration.audioPath,path.join(output,'narration-source.wav'));await fs.copyFile(narration.originalPath,path.join(output,'narration-original.media'));if(await hash(path.join(output,'narration-source.wav'))!==narration.sha256||await hash(path.join(output,'narration-original.media'))!==narration.originalSha256||await hash(path.join(output,'narration-receipt.json'))!==narration.receiptSha256)throw Error('Narration changed during acquisition handoff');
 for(const input of inputs.filter(x=>x.kind==='narrationText'))await fs.copyFile(input.path,path.join(output,'narration-text.txt'));
 const composition=path.join(child,'production/hyperframes');await fs.copyFile(voice,path.join(composition,'assets/launch-narration.wav'));const htmlPath=path.join(composition,'index.html');const html=attachAudio(await fs.readFile(htmlPath,'utf8'),'launch-narration.wav',finalDuration);await fs.writeFile(htmlPath,html);await checkComposition(job,composition,path.join(r.workspace,'narration-composition.log'));
 candidate=path.join(output,'launch.mp4');await command('ffmpeg',['-y','-v','error','-i',silentCandidate,'-i',voice,'-map','0:v:0','-map','1:a:0','-c:v','copy','-c:a','aac','-b:a','192k','-movflags','+faststart',candidate],{timeout:120000});
 narration={...narration,speechDuration,normalizedSha256:await hash(voice),listening:'not_attested'};
 }
 if(r.music){
 const source=path.join(output,'music-source.wav');await fs.copyFile(r.music.path,source);if(await hash(source)!==r.music.sha256)throw Error('Music changed during handoff');const mixed=path.join(child,'assets/launch-audio.wav');
 const inputs=['-y','-v','error','-stream_loop','-1','-i',source];if(narration)inputs.push('-i',path.join(child,'assets/launch-narration.wav'));
 const fade=Math.max(0,finalDuration-0.4);const filters=narration?`[0:a]volume=0.12,atrim=duration=${finalDuration},afade=t=out:st=${fade}:d=0.4[m];[1:a][m]amix=inputs=2:duration=longest:normalize=0,alimiter=limit=0.794:level=0[out]`:`[0:a]volume=0.12,atrim=duration=${finalDuration},afade=t=out:st=${fade}:d=0.4[out]`;
 await command('ffmpeg',[...inputs,'-filter_complex',filters,'-map','[out]','-ar','48000','-ac','2',mixed],{timeout:120000});candidate=path.join(output,'launch.mp4');await command('ffmpeg',['-y','-v','error','-i',silentCandidate,'-i',mixed,'-map','0:v:0','-map','1:a:0','-c:v','copy','-c:a','aac','-b:a','192k','-movflags','+faststart',candidate],{timeout:120000});
 const composition=path.join(child,'production/hyperframes');await fs.copyFile(mixed,path.join(composition,'assets/launch-audio.wav'));const index=path.join(composition,'index.html');await fs.writeFile(index,attachAudio(await fs.readFile(index,'utf8'),'launch-audio.wav',finalDuration));await checkComposition(job,composition,path.join(r.workspace,'music-composition.log'));
 }
 const metadata=await probe(candidate),video=metadata.streams.find(s=>s.codec_type==='video');const duration=Number(metadata.format.duration);if(!video||video.width!==1920||video.height!==1080||video.r_frame_rate!=='30/1'||Math.abs(duration-finalDuration)>0.12)throw Error('Final candidate metadata mismatch');if(Boolean(metadata.streams.find(s=>s.codec_type==='audio'))!==Boolean(narration||r.music))throw Error('Final audio presence mismatch');
 await command('ffmpeg',['-v','error','-xerror','-i',candidate,'-f','null','-'],{timeout:180000});const candidateSha256=await hash(candidate);
 const evidence={candidateSha256,duration,facts:r.facts,metadata,narration,fit,requestedDuration:r.duration,music:r.music||null,technical:'PASS',perceptual:'REVIEW_INCOMPLETE',missingCapabilities:(narration||r.music)?['visual_playback','audio_listening']:['visual_playback']};const review=path.join(output,'launch-review.json');await save(review,evidence);
 if(narration||r.music){await command(process.execPath,[path.join(own,'scripts/video-review.mjs'),job,path.join(child,'narration-review'),review],{cwd:job,log:path.join(r.workspace,'narration-review.log')});const bin=path.join(job,'.runtime/venv/bin/videoops');await command(bin,['review','render-attempt','--workspace',child,'--attempt-id','narration-1','--outcome','succeeded']);await command(bin,['review','submit-candidate','--workspace',child,'--candidate','output/launch.mp4','--render-attempt-id','narration-1']);const decision={version:'videoops-review-decision/v1',id:'narration-technical-1',candidate_sha256:candidateSha256,technical:'PASS',perceptual:'REVIEW_INCOMPLETE',reviewer:{identity:'product-launch video adapter',type:'technical_tool',capabilities_exercised:['deterministic_validation']},evidence:['output/launch-review.json','narration-review/planning/video-critic.json'],defects:[],reviewed_at:new Date().toISOString()};if(await exists(path.join(output,'narration-decision.json'))){const previous=await json(path.join(output,'narration-decision.json'));if(previous.candidate_sha256!==candidateSha256)throw Error('Narrated candidate changed during resume');decision.reviewed_at=previous.reviewed_at;}await save(path.join(output,'narration-decision.json'),decision);await command(bin,['review','record','--workspace',child,'--decision',path.join(output,'narration-decision.json'),'--authorize-local']);}
 if(await requestHash(r)!==fingerprint)throw Error('Video inputs changed while work was running');
 const inputs=[...(r.music?[{kind:'music',...r.music}]:[]),...r.images.map(a=>({kind:'image',path:a.path,sha256:a.sha256})),...await narrationInputs(r.narration)];
 const extra=narration?[silentCandidate,path.join(output,'draft.mp4'),path.join(output,'metadata.json'),path.join(output,'narration-original.media'),path.join(output,'narration-inputs.json'),path.join(child,'narration-generation/planning/media-generator.json'),path.join(child,'narration-review/planning/video-critic.json'),path.join(child,'production/hyperframes/index.html')]:[];if(r.music)extra.push(path.join(output,'music-source.wav'),path.join(child,'assets/launch-audio.wav'));if(r.music&&!narration)extra.push(path.join(output,'narration-inputs.json'),path.join(child,'narration-generation/planning/media-generator.json'),path.join(child,'narration-review/planning/video-critic.json'));if(await exists(path.join(output,'narration-text.txt')))extra.push(path.join(output,'narration-text.txt'));
 for(const name of (await fs.readdir(path.join(child,'planning'))).filter(n=>n.endsWith('.json')))extra.push(path.join(child,'planning',name));extra.push(path.join(child,'state.json'),path.join(child,'events.jsonl'),path.join(child,'assets/registry.json'));
 const evidencePaths=new Set([candidate,review,provenancePath,...extra,...(narration?[path.join(child,'assets/launch-narration.wav'),path.join(output,'narration-receipt.json'),path.join(output,'narration-source.wav')]:[])]);
 const files=await Promise.all([...evidencePaths].map(async p=>({path:p,sha256:await hash(p)})));
 const publication=await publishVideo(r,child,job,candidate,{candidateSha256,duration,childRunId:state.id,files});
 const exportRoot=publication.exportRoot;
 for(const file of publication.files)files.push({path:path.join(exportRoot,file.path),sha256:file.sha256});
 const result={schema:'kujo.product-launch.video/v1',status:'REVIEW_INCOMPLETE',exportRoot,childRun:state.id,childRunId:state.id,childWorkspace:child,candidateSha256,requestedDuration:r.duration,fit,duration,durationSeconds:duration,videoPath:candidate,paths:{video:candidate,review,state:path.join(child,'state.json'),events:path.join(child,'events.jsonl'),composition:path.join(child,'production/hyperframes')},factory:{commit:provenance.commit,provenancePath},narration,music:r.music||null,inputs,files};await save(resultPath,result);return result;
 }finally{await handle.close();await fs.unlink(lock);}
}
if(process.argv[1]&&import.meta.url===pathToFileURL(path.resolve(process.argv[1])).href){try{const file=process.argv[2];if(!file)throw Error('Usage: node src/video.mjs REQUEST_JSON');console.log(JSON.stringify(await runVideo(await json(file))));}catch(e){console.error(e.message);process.exitCode=1;}}
