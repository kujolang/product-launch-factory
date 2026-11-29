import json
from collections import OrderedDict
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import core
import launch

class IntegrityTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.run=self.root/'test-run';(self.run/'input').mkdir(parents=True)
        core.write(self.run/'input/brief.json',{'title':'test'})
        core.write(self.run/'package/article.md','Reviewed article')
    def tearDown(self): self.temp.cleanup()
    def test_paths_reject_escape_and_symlink(self):
        (self.root/'link').symlink_to(self.run,target_is_directory=True)
        for name in ['../outside','/etc/passwd','link/input','.',r'a\b']:
            with self.subTest(name=name),self.assertRaises(ValueError):core.confined(self.root,name)
    def test_inventory_rejects_symlinks(self):
        (self.run/'package/link').symlink_to(self.run/'input')
        with self.assertRaises(ValueError):core.inventory(self.run/'package')
    def test_bounded_copy_keeps_source_and_existing_destination(self):
        source=self.root/'source'
        core.write(source,'payload')
        target=self.root/'destination'
        core.write(target,'existing')
        with self.assertRaises(FileExistsError):
            core.copy_file(source,target)
        self.assertEqual(target.read_text(),'existing')
        with self.assertRaisesRegex(ValueError,'byte limit'):
            core.read_bytes(source,4)
        self.assertEqual(core.digest(source), core.copy_file(source,self.root/'copy'))

    def test_inventory_keeps_path_component_order_and_exact_json_bounds(self):
        for name in ['a-z.txt','a/z.txt','a/a.txt','a_.txt','ä.txt']:
            core.write(self.root/'tree'/name,name)
        entries=core.inventory(self.root/'tree')
        self.assertEqual(list(entries),sorted(entries,key=Path))
        sample=self.root/'tiny.json'
        sample.write_bytes(b'{}')
        self.assertEqual(core.read_bytes(sample,2),b'{}')
        with self.assertRaisesRegex(ValueError,'byte limit'):
            core.read_bytes(sample,1)

    def test_inventory_rejects_special_files_and_limits_entries(self):
        pipe=self.run/'package/pipe'
        os.mkfifo(pipe)
        with self.assertRaisesRegex(ValueError,'special file'):
            core.inventory(self.run/'package')
        with self.assertRaisesRegex(ValueError,'regular'):
            core.read_bytes(pipe,1024)
        pipe.unlink()
        (self.run/'package/empty').mkdir()
        with patch.object(core,'MAX_TREE_ENTRIES',1), self.assertRaisesRegex(ValueError,'entry limit'):
            core.inventory(self.run/'package')
        with self.assertRaisesRegex(ValueError,'overlaps'):
            core.copy_tree(self.run/'package',self.run/'package/nested-copy')

    def test_approval_requires_exact_hash_and_video_acknowledgment(self):
        h=core.seal(self.run)
        with self.assertRaises(ValueError):core.approve(self.run,'0'*64,'test reviewer',True)
        with self.assertRaises(ValueError):core.approve(self.run,h,'test reviewer',False)
        self.assertTrue(core.approve(self.run,h,'test reviewer',True)['approvalValid'])
        self.assertFalse(core.verify(self.run)['deploymentAuthorized'])
    def test_changed_added_deleted_outputs_invalidate(self):
        for mutation in ['changed','added','deleted']:
            with self.subTest(mutation=mutation):
                p=self.run/'package/article.md';core.write(p,'Reviewed article')
                extra=self.run/'package/extra';extra.unlink(missing_ok=True)
                core.seal(self.run)
                if mutation=='changed':p.write_text('Unreviewed')
                elif mutation=='added':extra.write_text('Unreviewed')
                else:p.unlink()
                with self.assertRaises(ValueError):core.verify(self.run)
    def test_preview_digest_cache_detects_same_size_edit_with_restored_mtime(self):
        core.seal(self.run)
        cache=OrderedDict()
        proof=core.verify(self.run,digest_cache=cache)
        with patch.object(core,'hash_stream',side_effect=AssertionError('already hashed')):
            self.assertEqual(core.verify(self.run,digest_cache=cache),proof)
        artifact=self.run/'package/article.md'
        original=artifact.stat()
        artifact.write_text('reviewed article')
        os.utime(artifact,ns=(original.st_atime_ns,original.st_mtime_ns))
        with self.assertRaisesRegex(ValueError,'Artifact drift'):
            core.verify(self.run,digest_cache=cache)

    def test_public_status_isolates_bad_runs_and_requires_valid_approval(self):
        core.write(self.run/'state.json',{'id':'test-run','status':'approved_local','stages':[]})
        core.write(self.run/'approval.json',{'videoReviewed':True})
        core.seal(self.run)
        core.write(self.root/'bad-run/state.json','Private malformed state')
        with patch.object(launch,'RUNS',self.root):
            records={record['id']:record for record in launch.statuses(public=True)}
        self.assertEqual(records['test-run']['status'],'approval_required')
        self.assertEqual(records['bad-run']['status'],'stale')
        self.assertNotIn('Private malformed state',json.dumps(records))

    def test_input_drift_invalidates_approval(self):
        h=core.seal(self.run);core.approve(self.run,h,'test reviewer',True)
        core.write(self.run/'input/brief.json',{'title':'changed'})
        with self.assertRaises(ValueError):core.verify(self.run)
    def test_resealed_package_loses_old_approval(self):
        h=core.seal(self.run);core.approve(self.run,h,'test reviewer',True)
        core.write(self.run/'package/article.md','Revised article');core.seal(self.run)
        self.assertFalse(core.verify(self.run)['approvalValid'])
    def test_resume_verifies_completed_stage_and_reuses_no_calls(self):
        core.write(self.run/'input-seal.json',core.inventory(self.run/'input'))
        core.write(self.run/'state.json',{'id':'test-run','stages':[]})
        # First stage succeeds; second fails. Resume must not invoke source again.
        calls=[]
        def source(run,out,fd):calls.append('source');core.write(out/'proof.json',{'ok':True});return {'ok':True}
        def blocked(*args):raise ValueError('intentional child failure')
        core.write(self.run/'input/factories.json',core.read(launch.ROOT/'sources.lock.json'))
        core.write(self.run/'input-seal.json',core.inventory(self.run/'input'))
        with patch.object(launch,'doctor',return_value={'ok':True}),patch.object(launch,'authenticate_children'),patch.object(launch,'source_stage',source),patch.object(launch,'editorial_stage',blocked):
            self.assertEqual(launch.advance(self.run)['status'],'blocked')
            self.assertEqual(launch.advance(self.run)['status'],'blocked')
            self.assertEqual(calls,['source'])
            handoff=self.run/'handoffs/source.json'
            original=core.read(handoff)
            core.write(handoff,{**original,'outputHash':'0'*64})
            self.assertIn('Invalid handoff identity',launch.advance(self.run)['error'])
            core.write(handoff,original)
            core.write(self.run/'stages/source/proof.json',{'ok':False})
            result=launch.advance(self.run)
            self.assertIn('Artifact drift',result['error'])
            self.assertEqual(calls,['source'])
    def test_resume_verifies_the_package_once_before_reporting_reuse(self):
        core.write(self.run/'state.json',{'id':'test-run','stages':[]})
        core.write(self.run/'input/brief.json',{'title':'test','video':{}})
        core.write(self.run/'input/factories.json',{'repositories':{}})
        inputs=core.inventory(self.run/'input')
        core.write(self.run/'input-seal.json',inputs)
        checksum=core.seal(self.run)
        dependencies={}
        for stage in launch.STAGES:
            core.write(self.run/'stages'/stage/'receipt.json',{'ok':True})
            files=core.inventory(self.run/'stages'/stage)
            output_hash=core.identity(files)
            core.write(self.run/'handoffs'/f'{stage}.json',{
                'schema':'kujo.product-launch.handoff/v1','stage':stage,'factoryRevisions':{},
                'inputHash':core.identity({'input':inputs,'dependencies':dependencies,'narration':{} if stage in ('video','package') else None}),
                'outputHash':output_hash,'files':files,
            })
            dependencies[stage]=output_hash

        with patch.object(launch,'verify',wraps=core.verify) as verify, patch.object(launch,'doctor') as doctor:
            result=launch.advance(self.run)
            self.assertEqual(result['status'],'approval_required',result.get('error'))
            self.assertEqual(result['packageSha256'],checksum)
            verify.assert_called_once_with(self.run)
            doctor.assert_not_called()

        journal=self.run/'events.jsonl'
        before=journal.read_text().count('"stage": "package", "status": "reused"')
        self.assertEqual(before,1)
        core.write(self.run/'package/article.md','Unreviewed replacement')
        result=launch.advance(self.run)
        self.assertEqual(result['status'],'blocked')
        self.assertIn('Artifact drift',result['error'])
        self.assertEqual(journal.read_text().count('"stage": "package", "status": "reused"'),before)

    def test_child_receipts_are_confined_to_their_workspaces(self):
        work=self.run/'work'
        child=work/'child-runs/child-01'
        child.mkdir(parents=True)
        receipt={'childRun':'child-01','path':str(child)}
        self.assertEqual(launch.child_run_root(work,receipt),child.resolve())
        with self.assertRaisesRegex(ValueError,'different workspace'):
            launch.child_run_root(work,{**receipt,'path':str(self.root)})
        export=work/'export'
        video=core.write(export/'launch.mp4','fixture')
        checksum=core.digest(video)
        receipt={'childRunId':'video-01','candidateSha256':checksum,'exportRoot':str(export)}
        core.write(export/'manifest.json',{'schema':'kujo.product-launch.video-export/v1',
                    'childRunId':'video-01','candidateSha256':checksum,
                    'files':[{'path':'launch.mp4','sha256':checksum}]})
        self.assertEqual(launch.video_export_root(work,receipt)[0],export.resolve())
        with self.assertRaisesRegex(ValueError,'different workspace'):
            launch.video_export_root(work,{**receipt,'exportRoot':str(self.root)})
        core.write(export/'launch.mp4','changed fixture')
        with self.assertRaisesRegex(ValueError,'Artifact drift'):
            launch.video_export_root(work,receipt)

    def test_changed_factory_pins_block_before_child_or_credentials(self):
        core.write(self.run/'input/factories.json',{'repositories':{}})
        core.write(self.run/'input-seal.json',core.inventory(self.run/'input'))
        core.write(self.run/'state.json',{'id':'test-run','mode':'live','stages':[],'stage':'source'})
        with patch.object(launch,'doctor') as doctor, patch.object(launch,'authenticate_children') as auth:
            state=launch.advance(self.run)
            self.assertEqual(state['status'],'blocked')
            self.assertIn('Pinned factory revisions changed',state['error'])
            doctor.assert_not_called()
            auth.assert_not_called()
            self.assertFalse((self.run/'stages/source').exists())

    def test_known_export_collision_skips_source_verification(self):
        occupied=core.write(self.root/'occupied','existing artifact')
        dangling=self.root/'dangling'
        dangling.symlink_to(self.root/'missing')
        with patch.object(launch,'verify',side_effect=AssertionError('must not read the package')):
            for target in [occupied,dangling]:
                with self.subTest(target=target.name), self.assertRaisesRegex(ValueError,'destination already exists'):
                    launch.export_campaign(self.run,target)
        self.assertEqual(occupied.read_text(),'existing artifact')
        self.assertTrue(dangling.is_symlink())
        self.assertEqual(list(self.root.glob('.launch-export-*')),[])

    def test_export_and_recorded_import_preserve_integrity_without_approval(self):
        core.write(self.run/'state.json',{'id':'test-run','mode':'live','stages':[]})
        core.write(self.run/'events.jsonl','')
        core.write(self.run/'handoffs/source.json',{'outputHash':'fixture'})
        h=core.seal(self.run);core.approve(self.run,h,'test reviewer',True)
        target=self.root/'docs/example-run'
        target.mkdir(parents=True)
        with self.assertRaisesRegex(ValueError,'already exists'):
            launch.export_campaign(self.run,target)
        self.assertEqual(list(target.iterdir()),[])
        target.rmdir()
        with launch.runner_lock(self.run), self.assertRaisesRegex(ValueError,'active runner'):
            launch.export_campaign(self.run,target)
        launch.export_campaign(self.run,target)
        self.assertFalse((target/'approval.json').exists())
        self.assertTrue(core.verify(target)['ok'])
        with patch.object(launch,'ROOT',self.root),patch.object(launch,'RUNS',self.root/'recorded'):
            result=launch.import_demo();self.assertEqual(result['providerCalls'],0)
            replay=self.root/'recorded/test-run'
            self.assertEqual(core.read(replay/'state.json')['mode'],'recorded')
            with self.assertRaisesRegex(ValueError,'read-only'):launch.advance(replay)
            core.write(replay/'package/article.md','Changed')
            with self.assertRaises(ValueError):launch.import_demo()

    def test_demo_rejects_a_resealed_replacement(self):
        core.write(self.run/'state.json',{'id':'test-run','mode':'live','stages':[]})
        core.seal(self.run)
        target=self.root/'docs/example-run'
        core.copy_tree(self.run,target)
        with patch.object(launch,'ROOT',self.root),patch.object(launch,'RUNS',self.root/'recorded'):
            launch.import_demo()
            replay=self.root/'recorded/test-run'
            core.write(replay/'package/article.md','Different output')
            self.assertTrue(core.seal(replay))
            with self.assertRaisesRegex(ValueError,'Existing run differs from recorded example'):
                launch.import_demo()
            self.assertEqual((replay/'package/article.md').read_text(),'Different output')

    def test_recorded_runs_cannot_carry_approval(self):
        state=self.run/'state.json'
        live={'id':'test-run','mode':'live','stages':[]}
        core.write(state,live)
        checksum=core.seal(self.run)
        self.assertTrue(core.approve(self.run,checksum,'Reviewer',True)['approvalValid'])
        core.write(state,{**live,'mode':'recorded','recordedExample':True})
        self.assertFalse(core.verify(self.run)['approvalValid'])
        with self.assertRaisesRegex(ValueError,'Recorded campaigns are read-only'):
            core.approve(self.run,checksum,'Reviewer',True)

    def test_package_seals_copy_inventory_and_rechecks_private_bytes(self):
        editorial=self.run/'stages/editorial/campaign'
        for name in ['article.md','newsletter.md','social.md','article.json','adaptations.json']:
            core.write(editorial/'output'/name,name)
        core.write(editorial/'phases/evidence-dossier.json',{'result':{}})
        core.write(editorial/'proposals/receipt.json',{})
        core.write(self.run/'stages/website/inspection/candidate/index.html','<p>site</p>')
        core.write(self.run/'stages/website/inspection/evidence/check.json',{})
        core.write(self.run/'stages/video/production/launch.mp4','video fixture')
        core.write(self.run/'handoffs/source.json',{})
        out=self.run/'stages/package'
        out.mkdir(parents=True)

        proof=launch.package_stage(self.run,out,None)
        self.assertEqual(proof['packageSha256'],core.seal(self.run))
        self.assertEqual(core.verify(self.run),proof)
        seal=core.write_package_manifest

        def altered(run,package,files):
            result=seal(run,package,files)
            core.write(package/'video/launch.mp4','changed after copying')
            return result

        with patch.object(launch,'write_package_manifest',side_effect=altered):
            with self.assertRaisesRegex(ValueError,'Artifact drift: video/launch.mp4'):
                launch.package_stage(self.run,out,None)
        self.assertEqual(core.verify(self.run),proof)

    def test_missing_next_package_input_preserves_existing_package(self):
        original=core.seal(self.run)
        out=self.run/'stages/package'
        out.mkdir(parents=True)
        with self.assertRaises(FileNotFoundError):
            launch.package_stage(self.run,out,None)
        self.assertEqual(core.verify(self.run)['packageSha256'],original)
        self.assertEqual(list(out.iterdir()),[])
        self.assertEqual(list(self.run.glob('.package-*')),[])

    def test_video_retry_preserves_failure_and_rejects_completed_handoff(self):
        core.write(self.run/'state.json',{'id':'test-run','mode':'live','status':'blocked','stage':'video'})
        core.write(self.run/'work/video/failure.json',{'reason':'missing CTA'})
        with patch.object(launch,'advance',return_value={'status':'running'}) as advance:
            self.assertEqual(launch.retry_video(self.run)['status'],'running')
            advance.assert_called_once_with(self.run)
        preserved=list((self.run/'work-history').glob('video-*/failure.json'))
        self.assertEqual(len(preserved),1)
        self.assertEqual(core.read(preserved[0])['reason'],'missing CTA')
        core.write(self.run/'handoffs/video.json',{'completed':True})
        with self.assertRaises(ValueError):launch.retry_video(self.run)

    def test_child_nonzero_is_not_success(self):
        with self.assertRaises(ValueError):launch.command(self.run,'failure',[sys.executable,'-c','raise SystemExit(7)'])
        self.assertEqual(core.read(self.run/'logs/failure-receipt.json')['exitCode'],7)

if __name__=='__main__':unittest.main()
