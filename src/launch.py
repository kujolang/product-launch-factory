#!/usr/bin/env python3
"""Versioned, resumable handoffs between the existing Kujo factories."""
import argparse
from collections import OrderedDict
from contextlib import contextmanager
import fcntl
import html
import heapq
import json
import mimetypes
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
import tempfile
from threading import BoundedSemaphore, Lock
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit
from core import ROOT, RUNTIME, RUNS, FACTORIES, now, read, write, digest, identity, regular_file, read_bytes
from core import confined, inventory, check_inventory, copy_file, copy_tree, validate_brief, write_package_manifest, verify, approve

STAGES = ['source', 'editorial', 'website', 'video', 'package']
NAMES = {'source': 'Source evidence', 'editorial': 'Publishing House',
         'website': 'WebOps', 'video': 'VideoOps', 'package': 'Launch review'}
ARTIFACT_CSP = "default-src 'none'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; script-src 'none'; connect-src 'none'; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"


def run_path(name):
    if not re.fullmatch(r'[a-z0-9-]{1,90}', name):
        raise ValueError('Invalid run ID')
    return confined(RUNS, name)


def event(run, stage, status, detail):
    with (run/'events.jsonl').open('a') as out:
        out.write(json.dumps({'at': now(), 'stage': stage, 'status': status, 'detail': detail})+'\n')


def command(run, label, args, cwd=None, lock_fd=None, timeout=3600):
    logs = run/'logs'
    logs.mkdir(exist_ok=True)
    started = time.monotonic()
    with (logs/(label+'.log')).open('a') as out:
        process = subprocess.Popen([str(x) for x in args], cwd=cwd or ROOT,
                    stdout=out, stderr=subprocess.STDOUT,
                    env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'},
                    pass_fds=(() if lock_fd is None else (lock_fd,)), start_new_session=True)
        try:
            write(logs/(label+'-process.json'), {'pid': process.pid, 'startedAt': now(), 'command': [str(x) for x in args]})
            code = process.wait(timeout=timeout)
        except BaseException:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
            raise
    receipt = {'command': [str(x) for x in args], 'exitCode': code,
               'durationSeconds': round(time.monotonic()-started, 3), 'finishedAt': now()}
    write(logs/(label+'-receipt.json'), receipt)
    if code:
        raise ValueError(label+' failed; inspect logs/'+label+'.log')
    return receipt


def doctor(repositories=None):
    checks = []
    repositories = read(ROOT/'sources.lock.json')['repositories'] if repositories is None else repositories
    for name, pin in repositories.items():
        path = FACTORIES/name
        try:
            actual = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=path, text=True).strip()
            dirty = subprocess.check_output(['git', 'status', '--porcelain'], cwd=path, text=True).strip()
            ok = not path.is_symlink() and actual == pin['commit'] and not dirty
            if name != 'software-factory':
                ok = ok and (path/'node_modules').is_dir() and (path/'.runtime/deps').is_dir()
        except (OSError, subprocess.CalledProcessError):
            ok = False
        checks.append({'name': name, 'ok': ok})
    checks.append({'name': 'ffmpeg', 'ok': bool(shutil.which('ffmpeg') and shutil.which('ffprobe'))})
    return {'ok': all(x['ok'] for x in checks), 'checks': checks,
            'providerConfigured': (RUNTIME/'provider/auth.json').is_file(), 'deploymentEnabled': False}


def authenticate_children():
    auth = confined(RUNTIME, 'provider/auth.json')
    try:
        contents = read_bytes(auth, 1024 * 1024)
    except FileNotFoundError:
        raise ValueError('Run npm run login before live campaigns') from None
    for name in ['publishing-house-factory', 'webops-factory', 'videoops-factory']:
        dest = confined(FACTORIES, name+'/.runtime/provider')
        dest.mkdir(parents=True, exist_ok=True, mode=0o700)
        target = dest/'auth.json'
        try:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            with regular_file(target, 1024 * 1024) as (_, info):
                if info.st_uid != os.getuid() or info.st_mode & 0o077:
                    raise ValueError('Child provider credentials require private user access')
            continue
        try:
            with os.fdopen(fd, 'wb') as out:
                out.write(contents)
        except BaseException:
            target.unlink()
            raise


def initialize(brief_path):
    path = Path(brief_path).resolve()
    brief = validate_brief(path)
    rid = time.strftime('%Y%m%d-%H%M%S', time.gmtime())+'-'+uuid.uuid4().hex[:8]
    run = run_path(rid)
    run.mkdir(parents=True, mode=0o700)
    try:
        return capture_run(run, path, brief)
    except BaseException:
        shutil.rmtree(run)
        raise


def capture_run(run, path, brief):
    (run/'input/sources').mkdir(parents=True)
    frozen = {**brief, 'sources': [], 'visuals': []}
    for source in brief['sources']:
        target = 'sources/'+source['id']+'.txt'
        copy_file(confined(path.parent, source['path']), run/'input'/target, 100_000)
        frozen['sources'].append({**source, 'path': target})
    for visual in brief.get('visuals', []):
        src = confined(path.parent, visual['path'])
        target = 'visuals/'+visual['id']+src.suffix.lower()
        (run/'input/visuals').mkdir(exist_ok=True)
        checksum = copy_file(src, run/'input'/target, 5_000_000)
        frozen['visuals'].append({**visual, 'path': target, 'sha256': checksum})
    copy_tree(confined(path.parent, brief['evidence']['path']), run/'input/evidence')
    frozen['evidence'] = {**brief['evidence'], 'path': 'evidence'}
    write(run/'input/brief.json', frozen)
    write(run/'input/factories.json', read(ROOT/'sources.lock.json'))
    write(run/'input-seal.json', inventory(run/'input'))
    state = {'schema': 'kujo.product-launch.run/v1', 'id': run.name, 'title': brief['title'],
             'status': 'ready', 'startedAt': now(), 'stage': 'source', 'stages': [],
             'mode': 'live', 'deploymentAuthorized': False}
    write(run/'state.json', state)
    event(run, 'source', 'ready', 'Launch brief and source evidence captured')
    return run


def source_stage(run, out, lock_fd):
    brief = read(run/'input/brief.json')
    evidence = run/'input/evidence'
    if brief['evidence']['kind'] == 'software-export':
        command(run, 'software-evidence', ['node', FACTORIES/'software-factory/factory/evidence.mjs', 'verify', evidence], lock_fd=lock_fd)
        result = {'factory': 'software-factory', 'operation': 'portable-evidence-verification',
                  'manifestSha256': digest(evidence/'manifest.json'), 'newSoftwareBuild': False}
    else:
        # The selected product already exists. Verify its retained WebOps package
        # without pretending a fresh Software Factory build took place.
        manifest = read(evidence/'package.json')
        if manifest.get('schema') != 'kujo.webops-factory.package/v1' or not manifest.get('files'):
            raise ValueError('Invalid WebOps evidence package')
        for f in manifest['files']:
            if digest(confined(evidence, f['path'])) != f['sha256']:
                raise ValueError('Product evidence drift: '+f['path'])
        state = read(evidence/'state.json')
        if state['status'] != 'approval_required' or read(evidence/'after-findings.json'):
            raise ValueError('Example product evidence did not pass its supported checks')
        result = {'factory': 'webops-factory', 'operation': 'existing-product-evidence',
                  'manifestSha256': digest(evidence/'package.json'), 'productRun': state['id'],
                  'counts': state['counts'], 'newSoftwareBuild': False}
    write(out/'verification.json', result)
    for source in brief['sources']:
        copy_file(confined(run/'input', source['path']), out/(source['id']+'.txt'), 100_000)
    return result


def child_run_root(workspace, receipt):
    child_id = receipt.get('childRun')
    if not isinstance(child_id, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,127}', child_id):
        raise ValueError('Invalid child run identifier')
    expected = confined(workspace, 'child-runs/'+child_id)
    if Path(receipt['path']).resolve() != expected or not expected.is_dir():
        raise ValueError('Child run receipt names a different workspace')
    return expected


def video_export_root(workspace, receipt):
    expected = confined(workspace, 'export')
    if Path(receipt['exportRoot']).resolve() != expected or not expected.is_dir():
        raise ValueError('Video export receipt names a different workspace')
    checksum = receipt.get('candidateSha256')
    if not isinstance(checksum, str) or not re.fullmatch(r'[a-f0-9]{64}', checksum):
        raise ValueError('Invalid launch video checksum')
    manifest = read(expected/'manifest.json')
    if (manifest.get('schema') != 'kujo.product-launch.video-export/v1' or
            manifest.get('childRunId') != receipt.get('childRunId') or
            manifest.get('candidateSha256') != receipt.get('candidateSha256') or
            not isinstance(manifest.get('files'), list)):
        raise ValueError('Invalid public video manifest')
    inventory_map = {}
    for entry in manifest['files']:
        path, checksum = entry['path'], entry['sha256']
        if path in inventory_map:
            raise ValueError('Duplicate video artifact receipt')
        inventory_map[path] = checksum
    if inventory_map.get('launch.mp4') != receipt.get('candidateSha256'):
        raise ValueError('Video receipt lacks the verified launch video')
    check_inventory(expected, inventory_map, ['manifest.json'])
    return expected, inventory_map


def editorial_stage(run, out, lock_fd):
    brief = read(run/'input/brief.json')
    work = run/'work/editorial'
    work.mkdir(parents=True, exist_ok=True)
    if not (work/'sources').exists():
        copy_tree(run/'input/sources', work/'sources')
    publishing = {k: brief[k] for k in ['title', 'audience', 'objective', 'voice', 'constraints', 'sources']}
    publishing['schema'] = 'kujo.publishing-house-factory.brief/v1'
    publishing['constraints'] = publishing['constraints']+[
        'Produce the article, newsletter, exactly three social posts and landing copy from captured evidence. Do not invent features or omit limitations.',
        'This is a draft launch package, not publication. Preserve exact claims and source references for downstream factories.',
        'Evidence claims may use only these sourceId values: '+', '.join(s['id'] for s in brief['sources'])+'. The brief, commissioning plan and review instructions are not evidence sources. Never cite brief or commission as sourceId; omit such claims.']
    write(work/'brief.json', publishing)
    request = write(work/'request.json', {'kind': 'publishing', 'factoryRoot': str(FACTORIES/'publishing-house-factory'),
                    'workspace': str(work), 'brief': str(work/'brief.json')})
    command(run, 'publishing-house', [sys.executable, ROOT/'scripts/child.py', request], lock_fd=lock_fd)
    result = read(work/'result.json')
    child = child_run_root(work, result)
    for name in ('output', 'phases', 'proposals'):
        copy_tree(confined(child, name), out/'campaign'/name)
    write(out/'child.json', result)
    return result


def landing(run, target):
    adaptations = read(run/'stages/editorial/campaign/output/adaptations.json')
    doc = adaptations['landing']
    brief = read(run/'input/brief.json')
    target.mkdir(parents=True, exist_ok=True)
    image = ''
    if brief.get('visuals'):
        visual = brief['visuals'][0]
        src = run/'input'/visual['path']
        name = 'product'+src.suffix
        copy_file(src, target/name, 5_000_000)
        image = '<img class="product" src="'+name+'" alt="'+html.escape(visual['description'], quote=True)+'">'
    body = ''.join('<p>'+html.escape(block['text'])+'</p>' for block in doc['blocks'])
    title = html.escape(doc['title'])
    source = html.escape(brief['sources'][0]['url'], quote=True)
    # Search description is a WebOps responsibility; it is intentionally absent
    # from this copy-only handoff rather than invented by the coordinator.
    page = '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>'+title+'</title><link rel="stylesheet" href="style.css"></head><body><header><b>Kujo</b><span>PRODUCT LAUNCH</span></header><main><div class="eyebrow">A CLEARER WAY TO WORK</div><h1>'+title+'</h1><a class="cta" href="'+source+'">Explore the project ↗</a>'+image+'<section>'+body+'</section><aside>Review candidate · Nothing deployed</aside></main><footer>Built with Kujo · kujolang.ai</footer></body></html>'
    write(target/'index.html', page)
    write(target/'style.css', 'html{background:#f5f5f0;color:#171919;font-family:Arial,sans-serif}body{margin:0}header,footer{padding:24px 6%;border-bottom:1px solid #c5c7c3;display:flex;justify-content:space-between}header b{font-size:28px;letter-spacing:-2px}header span,.eyebrow,footer,aside{font:12px monospace;letter-spacing:2px}main{max-width:1080px;margin:70px auto;padding:0 6%}h1{font-size:clamp(38px,6vw,72px);letter-spacing:-3px;line-height:1.05;max-width:1000px;margin:24px 0 36px}.cta{display:inline-block;background:#171919;color:#fff;padding:18px 24px;text-decoration:none;font-weight:bold}.product{display:block;width:100%;height:auto;margin-top:48px;border:1px solid #b9bcb8}section{max-width:780px;margin:56px 0}p{font-size:19px;line-height:1.7;white-space:pre-wrap;overflow-wrap:anywhere}aside{padding:25px 0;border-top:1px solid #a8aba6}footer{border-top:1px solid #c5c7c3;margin-top:60px}a:focus{outline:3px solid #777;outline-offset:4px}')


def website_stage(run, out, lock_fd):
    work = run/'work/website'
    work.mkdir(parents=True, exist_ok=True)
    if not (work/'site').exists():
        landing(run, work/'site')
    write(work/'brief.json', {'title': read(run/'input/brief.json')['title']+' — launch website',
          'site': 'site', 'objective': 'Complete the supported checks on this reviewed static launch page. Derive search metadata only from its actual copy. Preserve all factual qualifications and design. No deployment.'})
    request = write(work/'request.json', {'kind': 'webops', 'factoryRoot': str(FACTORIES/'webops-factory'),
                    'workspace': str(work), 'brief': str(work/'brief.json')})
    command(run, 'webops', [sys.executable, ROOT/'scripts/child.py', request], lock_fd=lock_fd)
    result = read(work/'result.json')
    child = child_run_root(work, result)
    for name in ('candidate', 'evidence'):
        copy_tree(confined(child, name), out/'inspection'/name)
    write(out/'child.json', result)
    return result


def video_stage(run, out, lock_fd):
    brief = read(run/'input/brief.json')
    evidence = read(run/'stages/editorial/campaign/phases/evidence-dossier.json')['result']
    facts = [{'text': c['text'], 'source': next(s['url'] for s in brief['sources'] if s['id'] == c['sourceId'])} for c in evidence['claims']]
    images = []
    for visual in brief.get('visuals', []):
        images.append({'id': visual['id'], 'path': str(run/'input'/visual['path']),
                       'sha256': visual['sha256'], 'source': visual['url'], 'rights': visual['rights']})
    screenshot = run/'stages/website/inspection/evidence/after/lens/screenshots/desktop.png'
    images.append({'id': 'launch-website', 'path': str(screenshot), 'sha256': digest(screenshot),
                   'source': 'Verified launch website from this run', 'rights': 'Owner-authorized campaign screenshot'})
    work = run/'work/video'
    work.mkdir(parents=True, exist_ok=True)
    request = write(work/'request.json', {'workspace': str(work), 'factoryRoot': str(FACTORIES/'videoops-factory'),
            'title': brief['title'], 'objective': brief['objective'], 'facts': facts, 'images': images,
            'cta': brief['video'].get('cta', 'Build your next factory with Kujo. Setup: '+brief['sources'][0]['url']),
            'duration': brief['video']['duration'], 'narration': brief['video'].get('narration', {'enabled': False})})
    command(run, 'videoops', ['node', ROOT/'src/video.mjs', request], lock_fd=lock_fd)
    result = read(work/'result.json')
    # The adapter exports a public artifact tree separate from its private job
    # checkout and credential home. Never recursively copy a whole worker tree.
    export, expected = video_export_root(work, result)
    copied = copy_tree(export, out/'production')
    copied.pop('manifest.json')
    if copied != expected:
        raise ValueError('Public video changed while copying the handoff')
    write(out/'child.json', result)
    return result


def package_stage(run, out, lock_fd):
    package = run/'package'
    history = confined(run, 'attempts/package-revisions')
    with tempfile.TemporaryDirectory(prefix='.package-', dir=run) as scratch:
        candidate = Path(scratch)/'package'
        candidate.mkdir()
        files = {}
        for name in ['article.md', 'newsletter.md', 'social.md', 'article.json', 'adaptations.json']:
            files[name] = copy_file(confined(run, 'stages/editorial/campaign/output/'+name), candidate/name)
        write(candidate/'evidence.json', read(confined(run, 'stages/editorial/campaign/phases/evidence-dossier.json'))['result'])
        for source, target in [
            ('stages/website/inspection/candidate', 'website'),
            ('stages/video/production', 'video'),
            ('handoffs', 'handoffs'),
            ('input', 'source-evidence'),
            ('stages/website/inspection/evidence', 'website-checks'),
            ('stages/editorial/campaign/proposals', 'editorial-proposals'),
        ]:
            copied = copy_tree(confined(run, source), candidate/target)
            files.update((target+'/'+name, checksum) for name, checksum in copied.items())
        write(candidate/'README.md', '# Launch review package\n\nReview the article, newsletter, three social posts, website and video. Handoffs and source evidence identify the exact inputs. Video listening and human editorial review remain required. Nothing has been deployed.\n')
        for name in ['evidence.json', 'README.md']:
            files[name] = digest(candidate/name)
        files = dict(sorted(files.items(), key=lambda entry: entry[0].split('/')))
        checksum = write_package_manifest(run, candidate, files)
        proof = verify(run, package=candidate)
        if proof['packageSha256'] != checksum:
            raise ValueError('Candidate manifest changed before package publication')
        write(out/'receipt.json', {'packageSha256': checksum, 'status': 'approval_required'})
        previous = None
        if package.is_symlink():
            raise ValueError('Expected plain package directory')
        if package.exists():
            history.mkdir(parents=True, exist_ok=True)
            previous = history / uuid.uuid4().hex
            package.rename(previous)
        try:
            candidate.rename(package)
        except BaseException:
            if previous is not None:
                previous.rename(package)
            raise
    return proof


def narration_fingerprint(run):
    config = read(run/'input/brief.json')['video'].get('narration') or {}
    result = {}
    for key in ['requestPath', 'authorizationPath', 'receiptPath', 'audioPath']:
        if key in config:
            result[key] = digest(Path(config[key]))
    return result


@contextmanager
def runner_lock(run):
    fd = os.open(run/'runner.lock', os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, 'a') as lock:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError('Expected a regular launch lock')
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('This launch still has an active runner or child; do not start another') from None
        yield lock


def advance(run):
    run = Path(run)
    with runner_lock(run) as lock:
        state = read(run/'state.json')
        if state.get('mode') == 'recorded':
            raise ValueError('Recorded campaigns are read-only; start a new live run')
        input_seal = read(run/'input-seal.json')
        check_inventory(run/'input', input_seal)
        repositories = read(run/'input/factories.json')['repositories']
        dependencies_checked = False
        provider_ready = False
        state['status'] = 'running'
        write(run/'state.json', state)
        stage_functions = [source_stage, editorial_stage, website_stage, video_stage, package_stage]
        package_reused = False
        try:
            for index, (name, operation) in enumerate(zip(STAGES, stage_functions)):
                deps = {s: read(run/'handoffs'/f'{s}.json')['outputHash'] for s in STAGES[:index]}
                signature = identity({'input': input_seal, 'dependencies': deps,
                                      'narration': narration_fingerprint(run) if name in ['video', 'package'] else None})
                handoff = run/'handoffs'/f'{name}.json'
                output = run/'stages'/name
                state['stage'] = name
                if handoff.exists():
                    prior = read(handoff)
                    if (prior.get('schema') != 'kujo.product-launch.handoff/v1' or
                            prior.get('stage') != name or prior.get('factoryRevisions') != repositories or
                            prior.get('outputHash') != identity(prior['files'])):
                        raise ValueError('Invalid handoff identity for '+name)
                    if prior['inputHash'] != signature:
                        raise ValueError('Handoff input changed; start a new launch version')
                    check_inventory(output, prior['files'])
                    if name == 'package':
                        package_reused = True
                    else:
                        event(run, name, 'reused', 'Exact prior handoff verified; no repeated provider calls')
                    continue
                if not dependencies_checked:
                    if read(ROOT/'sources.lock.json')['repositories'] != repositories:
                        raise ValueError('Pinned factory revisions changed; start a new launch version')
                    if not doctor(repositories)['ok']:
                        raise ValueError('Dependency check failed; run npm run setup and doctor')
                    dependencies_checked = True
                if name in ('editorial', 'website', 'video') and not provider_ready:
                    authenticate_children()
                    provider_ready = True
                attempt = run/'work'/name/'input-signature.json'
                if attempt.exists() and read(attempt)['sha256'] != signature:
                    raise ValueError('Incomplete stage inputs changed; start a new launch version')
                write(attempt, {'sha256': signature})
                if output.exists():
                    history = run/'attempts'/name/(str(time.time_ns()))
                    history.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(output), str(history))
                output.mkdir(parents=True)
                stage = {'id': name, 'name': NAMES[name], 'status': 'running', 'startedAt': now()}
                state['stages'] = [s for s in state['stages'] if s['id'] != name]+[stage]
                write(run/'state.json', state)
                event(run, name, 'started', NAMES[name]+' received verified inputs')
                started = time.monotonic()
                result = operation(run, output, lock.fileno())
                files = inventory(output)
                receipt = {'schema': 'kujo.product-launch.handoff/v1', 'stage': name,
                           'next': STAGES[index+1] if index+1<len(STAGES) else 'human-review',
                           'inputHash': signature, 'outputHash': identity(files), 'files': files,
                           'factoryRevisions': repositories,
                           'result': result, 'finishedAt': now()}
                write(handoff, receipt)
                stage.update(status='completed', durationSeconds=round(time.monotonic()-started, 3), finishedAt=now())
                write(run/'state.json', state)
                event(run, name, 'completed', 'Exact output inventory sealed for the next factory')
            state['packageSha256'] = verify(run)['packageSha256']
            if package_reused:
                event(run, 'package', 'reused', 'Exact prior handoff verified; no repeated provider calls')
            state['status'] = 'approval_required'
            state.pop('error', None)
        except Exception as error:
            state['status'] = 'blocked'
            state['error'] = str(error)
            for stage in state['stages']:
                if stage['status'] == 'running':
                    stage['status'] = 'blocked'
            event(run, state['stage'], 'blocked', str(error))
        state['updatedAt'] = now()
        write(run/'state.json', state)
        return state


def latest_directories(root, limit=60, *, pattern=r'[a-z0-9-]{1,90}'):
    if root.is_symlink() or not root.is_dir():
        return []
    with os.scandir(root) as entries:
        return heapq.nlargest(limit, (entry.name for entry in entries
            if re.fullmatch(pattern, entry.name) and entry.is_dir(follow_symlinks=False)))


def status_fields(item, fields):
    result = {}
    for key in fields:
        value = item.get(key)
        if isinstance(value, str):
            result[key] = value[:240]
        elif type(value) in (float, int):
            result[key] = value
    return result


def child_statuses(run):
    children = {}
    for stage, root, fields in [
        ('editorial', 'work/editorial/child-runs', ('status', 'phase_index', 'current_phase')),
        ('website', 'work/website/child-runs', ('status', 'phase', 'stage')),
        ('video', 'work/video/factory-job/.runtime/runs', ('status', 'phase', 'stage')),
    ]:
        try:
            runs = confined(run, root)
            if stage == 'editorial':
                child = Path(read(confined(run, 'work/editorial/child.json'))['path'])
                if child.parent != runs:
                    continue
                path = confined(runs, child.name+'/items/campaign.json')
            else:
                matches = latest_directories(runs, 1, pattern=r'[A-Za-z0-9_-]{1,180}')
                if not matches:
                    continue
                path = confined(runs, matches[0]+'/state.json')
            children[stage] = status_fields(read(path), fields)
        except (ValueError, OSError, KeyError, TypeError, AttributeError):
            continue
    return children


def statuses(*, digest_cache=None, public=False):
    records = []
    for rid in latest_directories(RUNS):
        run = RUNS/rid
        try:
            run = run_path(rid)
            state = read(confined(run, 'state.json'))
            # Older imported fixtures retain their original run mode and schema.
            if (state['id'] != rid or not isinstance(state['status'], str) or
                    not isinstance(state['stages'], list)):
                continue
            if confined(run, 'package/manifest.json').exists():
                proof = verify(run, digest_cache=digest_cache)
                if proof['approvalValid']:
                    state['status'] = 'approved_local'
                elif state['status'] == 'approved_local':
                    state['status'] = 'approval_required'
            elif state.get('status') == 'approved_local':
                state['status'] = 'stale'
        except FileNotFoundError:
            continue
        except (ValueError, OSError, KeyError, TypeError, AttributeError) as error:
            state = {'id': rid, 'title': rid, 'status': 'stale', 'stages': [],
                     'error': 'Campaign state or package failed verification' if public else str(error)}
        state['children'] = child_statuses(run) if not run.is_symlink() else {}
        if public:
            stages = [status_fields(stage, ('id', 'status', 'durationSeconds'))
                      for stage in state['stages'][:len(STAGES)] if isinstance(stage, dict)]
            error = state.get('error')
            state = {**status_fields(state, ('id', 'title', 'mode', 'status')),
                     'error': 'Review the campaign in the local CLI for details.' if error else '',
                     'stages': stages, 'children': state['children']}
        records.append(state)
    return records


PREVIEW_FILES = {
    'package/manifest.json', 'package/adaptations.json',
    'package/article.md', 'package/newsletter.md', 'package/social.md',
    'package/video/launch.mp4', 'stages/video/production/launch.mp4',
    *(f'stages/editorial/campaign/output/{name}.md' for name in ('article', 'newsletter', 'social')),
}
WEBSITE_PREVIEW_ROOTS = ('package/website/', 'stages/website/inspection/candidate/')
PREVIEW_SUFFIXES = {'.html', '.css', '.png', '.jpg', '.jpeg', '.webp', '.svg', '.woff', '.woff2'}


def preview_path(run, relative):
    if relative not in PREVIEW_FILES:
        remainder = next((relative[len(prefix):] for prefix in WEBSITE_PREVIEW_ROOTS
                          if relative.startswith(prefix)), '')
        if (not remainder or Path(remainder).suffix.lower() not in PREVIEW_SUFFIXES or
                any(not part or part.startswith('.') for part in remainder.split('/'))):
            raise ValueError('Artifact is unavailable in the preview')
    return confined(run, relative)


class FloorServer(ThreadingHTTPServer):
    def __init__(self, address, handler):
        self.slots = BoundedSemaphore(16)
        self.status_lock = Lock()
        self.digest_cache = OrderedDict()
        super().__init__(address, handler)

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(8)
        return connection, address

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()


def serve(port):
    class Handler(BaseHTTPRequestHandler):
        def headers_for(self, status, media_type, size):
            self.send_response(status)
            self.send_header('Content-Type', media_type)
            self.send_header('Content-Length', str(size))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')

        def json_response(self, value):
            body = json.dumps(value).encode('utf-8')
            self.headers_for(200, 'application/json', len(body))
            self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
            self.end_headers()
            self.wfile.write(body)

        def file_response(self, file, artifact):
            with regular_file(file) as (stream, info):
                size = info.st_size
                start, end, status = 0, size-1, 200
                requested = self.headers.get('Range')
                if requested:
                    match = re.fullmatch(r'bytes=([0-9]{1,12})-([0-9]{0,12})', requested)
                    if match:
                        start = int(match[1])
                        end = min(int(match[2]) if match[2] else end, end)
                    if not match or start > end:
                        self.send_response(416)
                        self.send_header('Content-Range', f'bytes */{size}')
                        self.send_header('Content-Length', '0')
                        self.end_headers()
                        return
                    status = 206
                self.headers_for(status, mimetypes.guess_type(file)[0] or 'application/octet-stream', end-start+1)
                self.send_header('Accept-Ranges', 'bytes')
                if status == 206:
                    self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
                if artifact:
                    self.send_header('Content-Security-Policy', ARTIFACT_CSP)
                self.end_headers()
                stream.seek(start)
                remaining = end-start+1
                while remaining:
                    chunk = stream.read(min(65536, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)

        def do_GET(self):
            host = self.headers.get('Host')
            if self.headers.get_all('Host') != [host] or host not in [f'127.0.0.1:{port}', f'localhost:{port}']:
                self.send_error(403)
                return
            try:
                path = unquote(urlsplit(self.path).path)
                if path == '/api/runs':
                    if (self.headers.get('Sec-Fetch-Site') == 'cross-site' or
                            self.headers.get('Origin', f'http://{host}') != f'http://{host}'):
                        self.send_error(403)
                        return
                    with self.server.status_lock:
                        records = statuses(digest_cache=self.server.digest_cache, public=True)
                    self.json_response(records)
                elif path == '/':
                    self.file_response(ROOT/'web/index.html', False)
                elif path.startswith('/artifact/'):
                    parts = path.split('/')
                    run = run_path(parts[2])
                    relative = '/'.join(parts[3:])
                    if relative in {f'handoffs/{name}.json' for name in STAGES}:
                        receipt = read(confined(run, relative))
                        summary = {key: receipt[key] for key in ('inputHash', 'outputHash', 'next', 'finishedAt')}
                        summary['fileCount'] = len(receipt['files'])
                        self.json_response(summary)
                    else:
                        self.file_response(preview_path(run, relative), True)
                else:
                    self.send_error(404)
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                self.close_connection = True
            except (ValueError, OSError, KeyError, IndexError, TypeError):
                self.send_error(404)

        def log_message(self, *_):
            pass

    print(f'Product Launch Factory: http://127.0.0.1:{port}', flush=True)
    with FloorServer(('127.0.0.1', port), Handler) as server:
        server.serve_forever()

def retry_video(run):
    with runner_lock(run):
        state = read(run/'state.json')
        if state.get('mode') != 'live' or state.get('status') != 'blocked' or state.get('stage') != 'video' or (run/'handoffs/video.json').exists():
            raise ValueError('A new video attempt requires a blocked live video stage without a completed handoff')
        work = run/'work/video'
        if (work/'.video-lock').exists():
            raise ValueError('Video lock still exists; inspect its process before retrying')
        history = run/'work-history'/('video-'+str(time.time_ns()))
        history.parent.mkdir(exist_ok=True)
        shutil.move(str(work), str(history))
        event(run, 'video', 'retry-requested', 'Blocked video attempt preserved at '+history.relative_to(run).as_posix())
    return advance(run)


def export_campaign(run, destination):
    destination = Path(destination).absolute()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with runner_lock(run):
        if os.path.lexists(destination):
            raise ValueError('Export destination already exists')
        proof = verify(run)
        with tempfile.TemporaryDirectory(prefix='.launch-export-', dir=destination.parent) as scratch:
            staging = Path(scratch)
            for name in ['input', 'package', 'handoffs']:
                copy_tree(confined(run, name), staging/name)
            for name in ['state.json', 'events.jsonl']:
                copy_file(confined(run, name), staging/name)
            if verify(staging)['packageSha256'] != proof['packageSha256']:
                raise ValueError('Source package changed during export')
            try:
                destination.mkdir(mode=0o700)
            except FileExistsError:
                raise ValueError('Export destination already exists') from None
            try:
                for name in ['input', 'handoffs', 'package', 'events.jsonl', 'state.json']:
                    (staging/name).rename(destination/name)
            except BaseException:
                shutil.rmtree(destination)
                raise
    return {**proof, 'export': str(destination), 'approvalExported': False}


def import_demo():
    source = ROOT/'docs/example-run'
    state = read(source/'state.json')
    expected = verify(source)['packageSha256']
    target = run_path(state['id'])
    if target.exists():
        if read(target/'state.json').get('mode') != 'recorded':
            raise ValueError('A live campaign already uses this ID; refusing to replace it')
        if verify(target)['packageSha256'] != expected:
            raise ValueError('Existing run differs from recorded example')
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='.recorded-', dir=target.parent) as scratch:
            staging = Path(scratch)/'campaign'
            copy_tree(source, staging)
            if verify(staging)['packageSha256'] != expected:
                raise ValueError('Recorded example changed during import')
            state['mode'] = 'recorded'
            state['recordedExample'] = True
            write(staging/'state.json', state)
            target.mkdir(mode=0o700)
            try:
                for entry in staging.iterdir():
                    if entry.name != 'state.json':
                        entry.rename(target/entry.name)
                (staging/'state.json').rename(target/'state.json')
            except BaseException:
                shutil.rmtree(target)
                raise
    return {'ok': True, 'run': state['id'], 'mode': 'recorded', 'providerCalls': 0}


def main():
    parser = argparse.ArgumentParser(description='Coordinate reviewed launch artifacts; no deployment.')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('doctor')
    sub.add_parser('status')
    sub.add_parser('demo')
    sub.add_parser('run').add_argument('brief')
    sub.add_parser('resume').add_argument('run')
    sub.add_parser('retry-video').add_argument('run')
    sub.add_parser('verify').add_argument('run')
    p = sub.add_parser('export')
    p.add_argument('run')
    p.add_argument('destination')
    p = sub.add_parser('approve')
    p.add_argument('run')
    p.add_argument('--package-sha256', required=True)
    p.add_argument('--reviewer', required=True)
    p.add_argument('--video-reviewed', action='store_true')
    p = sub.add_parser('serve')
    p.add_argument('--port', type=int, default=4384)
    args = parser.parse_args()
    if args.command == 'serve':
        serve(args.port)
        return 0
    if args.command == 'demo':
        result = import_demo()
    elif args.command == 'doctor':
        result = doctor()
    elif args.command == 'status':
        result = statuses()
    elif args.command == 'retry-video':
        result = retry_video(run_path(args.run))
    elif args.command == 'export':
        result = export_campaign(run_path(args.run), args.destination)
    elif args.command == 'verify':
        result = verify(run_path(args.run))
    elif args.command == 'approve':
        run = run_path(args.run)
        with runner_lock(run):
            result = approve(run, args.package_sha256, args.reviewer, args.video_reviewed)
    else:
        run = initialize(args.brief) if args.command == 'run' else run_path(args.run)
        print('Launch run: '+run.name, flush=True)
        result = advance(run)
    print(json.dumps(result, indent=2))
    return 1 if isinstance(result, dict) and (result.get('status') == 'blocked' or result.get('ok') is False) else 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError, KeyError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
