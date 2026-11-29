"""Bounded local artifacts and exact-version handoffs."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
from contextlib import contextmanager
import tempfile
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / '.runtime'
RUNS = RUNTIME / 'runs'
FACTORIES = RUNTIME / 'factories'


def now():
    return datetime.now(timezone.utc).isoformat()


MAX_ARTIFACT_BYTES = 512 * 1024 * 1024
MAX_JSON_BYTES = 8 * 1024 * 1024
MAX_ARTIFACT_FILES = 12_000
MAX_TREE_ENTRIES = 24_000
MAX_CACHED_DIGESTS = 24_000
DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def file_stamp(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@contextmanager
def regular_file(path, maximum=MAX_ARTIFACT_BYTES, parent_fd=None):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent_fd)
    with os.fdopen(fd, 'rb') as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('Expected regular file')
        if info.st_size > maximum:
            raise ValueError('File exceeds byte limit')
        yield source, info


def check_file_stamp(source, info, path, parent_fd=None):
    if (file_stamp(os.fstat(source.fileno())) != file_stamp(info) or
            file_stamp(os.stat(path, dir_fd=parent_fd, follow_symlinks=False)) != file_stamp(info)):
        raise ValueError('File changed during inspection')


def read_bytes(path, maximum):
    with regular_file(path, maximum) as (source, info):
        contents = source.read(info.st_size + 1)
        if len(contents) != info.st_size:
            raise ValueError('File changed during inspection')
        check_file_stamp(source, info, path)
    return contents


def read(path, maximum=MAX_JSON_BYTES):
    return json.loads(read_bytes(path, maximum).decode('utf-8'))

def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as out:
            out.write(value if isinstance(value, str) else json.dumps(value, indent=2)+'\n')
        os.replace(tmp, path)
    finally:
        if Path(tmp).exists():
            Path(tmp).unlink()
    return path


def hash_stream(source, size, destination=None):
    h = hashlib.sha256()
    remaining = size
    while remaining:
        chunk = source.read(min(1024 * 1024, remaining))
        if not chunk:
            raise ValueError('File was truncated during inspection')
        remaining -= len(chunk)
        h.update(chunk)
        if destination is not None:
            destination.write(chunk)
    if source.read(1):
        raise ValueError('File grew during inspection')
    return h.hexdigest()


def digest(path):
    with regular_file(path) as (source, info):
        checksum = hash_stream(source, info.st_size)
        check_file_stamp(source, info, path)
    return checksum

def identity(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def confined(root, relative):
    root = Path(root)
    if root.is_symlink():
        raise ValueError('Symlink artifact root')
    root = root.resolve()
    if not isinstance(relative, str) or not relative or '\\' in relative or '\x00' in relative:
        raise ValueError('Invalid relative path')
    parts = Path(relative)
    if parts.is_absolute() or '..' in parts.parts:
        raise ValueError('Path escapes artifact root')
    p = root
    for part in parts.parts:
        p = p / part
        if p.is_symlink():
            raise ValueError('Symlinks are not accepted')
    resolved = p.resolve()
    if resolved == root or not resolved.is_relative_to(root):
        raise ValueError('Path escapes artifact root')
    return p


def inventory(root, exclude=(), *, destination=None, digest_cache=None):
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError('Expected plain artifact directory')
    skip = set(exclude)
    result = {}
    total_bytes = 0
    entry_count = 0

    def walk(directory_fd, prefix, depth):
        nonlocal entry_count, total_bytes
        if depth > 128:
            raise ValueError('Artifact directory nesting exceeds limit')
        with os.scandir(directory_fd) as entries:
            for entry in entries:
                entry_count += 1
                if entry_count > MAX_TREE_ENTRIES:
                    raise ValueError('Artifact directory exceeds entry limit')
                relative = prefix + entry.name
                if entry.is_symlink():
                    raise ValueError('Artifact tree contains a symlink')
                if entry.is_dir(follow_symlinks=False):
                    child = os.open(entry.name, DIRECTORY_FLAGS, dir_fd=directory_fd)
                    try:
                        if destination is not None:
                            (destination / relative).mkdir()
                        walk(child, relative + '/', depth + 1)
                    finally:
                        os.close(child)
                    continue
                if not entry.is_file(follow_symlinks=False):
                    raise ValueError('Artifact tree contains a special file')
                if relative in skip:
                    continue
                if len(result) >= MAX_ARTIFACT_FILES:
                    raise ValueError('Artifact inventory exceeds file limit')
                with regular_file(entry.name, MAX_ARTIFACT_BYTES - total_bytes, directory_fd) as (source, info):
                    total_bytes += info.st_size
                    stamp = file_stamp(info)
                    if destination is None:
                        checksum = digest_cache.get(stamp) if digest_cache is not None else None
                        if checksum is None:
                            checksum = hash_stream(source, info.st_size)
                    else:
                        with (destination / relative).open('xb') as copied:
                            checksum = hash_stream(source, info.st_size, copied)
                    check_file_stamp(source, info, entry.name, directory_fd)
                    if digest_cache is not None:
                        digest_cache[stamp] = checksum
                        digest_cache.move_to_end(stamp)
                        if len(digest_cache) > MAX_CACHED_DIGESTS:
                            digest_cache.popitem(last=False)
                    result[relative] = checksum

    directory = os.open(root, DIRECTORY_FLAGS)
    try:
        walk(directory, '', 0)
    finally:
        os.close(directory)
    # These are POSIX relative paths assembled from directory entries. Comparing
    # their components preserves pathlib ordering without constructing a Path per file.
    return dict(sorted(result.items(), key=lambda item: item[0].split('/')))

def check_inventory(root, expected, exclude=(), *, digest_cache=None):
    actual = inventory(root, exclude, digest_cache=digest_cache)
    if actual != expected:
        changed = sorted(k for k in set(actual) | set(expected) if actual.get(k) != expected.get(k))
        raise ValueError('Artifact drift: '+', '.join(changed[:8]))
    return actual


def copy_file(source_path, target, maximum=MAX_ARTIFACT_BYTES):
    target = Path(target)
    created = False
    try:
        with regular_file(source_path, maximum) as (source, info):
            with target.open('xb') as copied:
                created = True
                checksum = hash_stream(source, info.st_size, copied)
            check_file_stamp(source, info, source_path)
        return checksum
    except BaseException:
        if created:
            target.unlink(missing_ok=True)
        raise


def copy_tree(source, target):
    source = Path(source)
    target = Path(target)
    if target.resolve().is_relative_to(source.resolve()):
        raise ValueError('Artifact destination overlaps its source')
    target.mkdir(parents=True)
    try:
        return inventory(source, destination=target)
    except BaseException:
        shutil.rmtree(target)
        raise

def validate_brief(path):
    path = Path(path).resolve()
    brief = read(path, 64_000)
    required = {'schema', 'title', 'audience', 'objective', 'voice', 'constraints', 'sources', 'evidence', 'video'}
    if set(brief) - {'visuals'} != required or brief['schema'] != 'kujo.product-launch.brief/v1':
        raise ValueError('Use the documented launch brief schema')
    for name in ['title', 'audience', 'objective', 'voice']:
        if not isinstance(brief[name], str) or not brief[name].strip() or len(brief[name]) > 8000:
            raise ValueError('Invalid brief '+name)
    if len(brief['title']) > 180:
        raise ValueError('Title must be at most 180 characters')
    if not isinstance(brief['constraints'], list) or len(brief['constraints']) > 15 or any(not isinstance(x, str) or len(x)>1500 for x in brief['constraints']):
        raise ValueError('Use up to 15 short constraints')
    if not isinstance(brief['sources'], list) or not 1 <= len(brief['sources']) <= 8:
        raise ValueError('Provide 1–8 captured text sources')
    import re
    from urllib.parse import urlsplit
    seen = set()
    for s in brief['sources']:
        if set(s) != {'id', 'path', 'url'} or not re.fullmatch('[a-z][a-z0-9-]{0,39}', s['id']) or s['id'] in seen:
            raise ValueError('Invalid or duplicate source')
        seen.add(s['id'])
        p = confined(path.parent, s['path'])
        if not read_bytes(p, 100_000).decode('utf-8').strip():
            raise ValueError('Sources must be nonempty UTF-8 files under 100 KB')
        url = urlsplit(s['url'])
        if url.scheme != 'https' or not url.hostname or url.username or url.password:
            raise ValueError('Source provenance needs a public HTTPS URL')
    evidence = brief['evidence']
    if set(evidence) != {'kind', 'path'} or evidence['kind'] not in ['software-export', 'webops-package']:
        raise ValueError('Provide Software Factory or WebOps evidence')
    inventory(confined(path.parent, evidence['path']))
    video = brief['video']
    if set(video) - {'duration', 'narration', 'cta'} or 'duration' not in video or not isinstance(video['duration'], (int, float)) or not 12 <= video['duration'] <= 60:
        raise ValueError('Video duration must be 12–60 seconds')
    if 'cta' in video and (not isinstance(video['cta'], str) or not video['cta'].strip() or len(video['cta'])>120):
        raise ValueError('Video CTA must be 1–120 characters')
    if video.get('narration') is not None and not isinstance(video['narration'], dict):
        raise ValueError('Narration must be an explicit authorization/receipt object')
    visuals = brief.get('visuals', [])
    if not isinstance(visuals, list) or len(visuals)>3:
        raise ValueError('Use at most three product visuals')
    visual_ids = set()
    for visual in visuals:
        if set(visual) != {'id', 'path', 'url', 'description', 'rights'} or not re.fullmatch('[a-z][a-z0-9-]{0,39}', visual['id']):
            raise ValueError('Invalid visual registration')
        if visual['id'] in visual_ids or visual['id'] in ['launch-website', 'kujo-logo', 'departure-mono', 'narration', 'music']:
            raise ValueError('Duplicate or reserved visual ID')
        visual_ids.add(visual['id'])
        p = confined(path.parent, visual['path'])
        if p.suffix.lower() not in ['.png', '.jpg', '.jpeg'] or not p.is_file() or p.stat().st_size > 5_000_000:
            raise ValueError('Use a local PNG/JPEG under 5 MB')
        if not all(isinstance(visual[k], str) and visual[k].strip() for k in ['url', 'description', 'rights']):
            raise ValueError('Visual source, description and rights are required')
    if len(brief.get('visuals', [])) > 4:
        raise ValueError('Use at most four product visuals')
    return brief


def seal(run, *, package=None):
    run = Path(run)
    package = run/'package' if package is None else Path(package)
    files = inventory(package, ['manifest.json'])
    return write_package_manifest(run, package, files)


def write_package_manifest(run, package, files):
    """Write a manifest from an inventory that the publisher will verify independently."""
    if not files:
        raise ValueError('Cannot seal an empty launch')
    manifest = {'schema': 'kujo.product-launch.package/v1', 'run': run.name,
                'files': files, 'inputHash': identity(inventory(run/'input')),
                'reviewRequired': ['editorial', 'website', 'video-playback-and-listening'],
                'deploymentAuthorized': False}
    write(package/'manifest.json', manifest)
    return digest(package/'manifest.json')


def verify(run, *, digest_cache=None, package=None):
    run = Path(run)
    package = run/'package' if package is None else Path(package)
    encoded = read_bytes(package/'manifest.json', MAX_JSON_BYTES)
    m = json.loads(encoded)
    state = read(run/'state.json') if (run/'state.json').exists() else None
    expected_id = state['id'] if state is not None else run.name
    if m.get('schema') != 'kujo.product-launch.package/v1' or m.get('run') != expected_id:
        raise ValueError('Invalid launch package identity')
    check_inventory(package, m['files'], ['manifest.json'], digest_cache=digest_cache)
    if identity(inventory(run/'input', digest_cache=digest_cache)) != m['inputHash']:
        raise ValueError('Captured inputs changed; approval is invalid')
    checksum = hashlib.sha256(encoded).hexdigest()
    recorded = state is not None and state.get('mode') == 'recorded'
    approval = read(run/'approval.json') if not recorded and (run/'approval.json').exists() else None
    approved = bool(isinstance(approval, dict) and
                    approval.get('schema') == 'kujo.product-launch.approval/v1' and
                    approval.get('scope') == 'local-launch-package-only' and
                    isinstance(approval.get('reviewer'), str) and approval['reviewer'].strip() and
                    approval.get('deploymentAuthorized') is False and
                    approval.get('packageSha256') == checksum and approval.get('videoReviewed') is True)
    return {'ok': True, 'packageSha256': checksum, 'files': len(m['files']),
            'approvalValid': approved, 'deploymentAuthorized': False}


def approve(run, expected, reviewer, video_reviewed):
    run = Path(run)
    state = run/'state.json'
    if state.exists() and read(state).get('mode') == 'recorded':
        raise ValueError('Recorded campaigns are read-only')
    if not reviewer.strip() or len(reviewer)>200 or not video_reviewed:
        raise ValueError('Explicit reviewer and full video review acknowledgment required')
    result = verify(run)
    if result['packageSha256'] != expected:
        raise ValueError('Approval must name the current exact package hash')
    write(Path(run)/'approval.json', {'schema': 'kujo.product-launch.approval/v1',
          'packageSha256': expected, 'reviewer': reviewer, 'videoReviewed': True,
          'recordedAt': now(), 'scope': 'local-launch-package-only', 'deploymentAuthorized': False})
    return verify(run)
