"""Inventory project artifacts and recycle an expressly approved unchanged item."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
import subprocess
import sys


CACHES = {'__pycache__', '.pytest_cache', '.mypy_cache', '.ruff_cache', '.vite', '.turbo'}
REVIEW_DIRS = {'node_modules', '.venv', 'venv', 'dist', 'build', 'target', 'coverage', 'tmp', 'temp'}
PROTECTED = {
    '.git', '.svn', '.hg', '.agents', '.codex', '.claude', '.aws', '.ssh', '.github',
    'data', 'database', 'backup', 'backups', 'archive', '_archive', 'release', 'releases',
    'deliverables', 'rollback', '归档', '备份', '交付', '会话记录', '工作记录',
}
PROJECT_MARKERS = {
    'package.json', 'pyproject.toml', 'requirements.txt', 'cargo.toml', 'go.mod',
    'pom.xml', 'composer.json', 'pubspec.yaml', 'cmakelists.txt', 'gemfile',
    'makefile', 'build.gradle', 'build.gradle.kts', 'uv.lock',
}
PRIVATE_SUFFIXES = {'.db', '.sqlite', '.sqlite3', '.pem', '.pfx', '.key', '.bak'}
REPARSE_POINT = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400)


def plain_stat(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & REPARSE_POINT:
        raise ValueError('symbolic link or Windows reparse point')
    if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
        raise ValueError('unsupported filesystem object')
    return info


def protected(path):
    name = path.name.casefold()
    return (
        name in PROTECTED or name.startswith(('.env', '.gitmodules', '.netrc'))
        or name in {'agents.md', 'claude.md', '.npmrc', '.pypirc', 'credentials.json'}
        or path.suffix.casefold() in PRIVATE_SUFFIXES
    )


def project_root(raw_path):
    root = Path(raw_path)
    if not root.is_absolute() or '..' in root.parts or root == Path(root.anchor):
        raise ValueError('provide a specific absolute project root')
    if os.name == 'nt' and not re.fullmatch(r'[A-Za-z]:', root.drive):
        raise ValueError('use a local drive path')
    for part in reversed((root, *root.parents)):
        if not stat.S_ISDIR(plain_stat(part).st_mode) or protected(part):
            raise ValueError('project root or ancestor is protected or is not a directory')
    return root.resolve(strict=True)


def git(root, *args):
    environment = {name: value for name, value in os.environ.items() if not name.upper().startswith('GIT_')}
    environment.update(LC_ALL='C', GIT_OPTIONAL_LOCKS='0')
    executable = 'git'
    if os.name == 'nt':
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\GitForWindows') as key:
            install, _ = winreg.QueryValueEx(key, 'InstallPath')
        executable = str(Path(install) / 'cmd' / 'git.exe')
        if not Path(executable).is_absolute():
            raise ValueError('invalid Git for Windows installation path')
    return subprocess.run(
        [executable, '-c', 'core.fsmonitor=false', '-C', str(root), *args],
        env=environment, capture_output=True, timeout=30, check=False,
    )


def tracked_paths(root):
    probe = git(root, 'rev-parse', '--show-toplevel')
    if probe.returncode:
        if (b'not a git repository' not in probe.stderr
                or any(os.path.lexists(parent / '.git') for parent in (root, *root.parents))):
            raise ValueError('cannot verify Git project boundary')
        if not any(entry.is_file() and entry.name.casefold() in PROJECT_MARKERS for entry in root.iterdir()):
            raise ValueError('no Git root or supported project marker at the selected path')
        return set(), set()
    if Path(probe.stdout.decode('utf-8').rstrip('\r\n')).resolve(strict=True) != root:
        raise ValueError('use the exact Git project or worktree root')
    listing = git(root, 'ls-files', '--cached', '-z')
    if listing.returncode:
        raise ValueError('cannot verify Git index')
    head = git(root, 'rev-parse', '--quiet', '--verify', 'HEAD')
    listings = [listing.stdout]
    if head.returncode == 0:
        committed = git(root, 'ls-tree', '-r', '--name-only', '-z', 'HEAD')
        if committed.returncode:
            raise ValueError('cannot verify Git HEAD')
        listings.append(committed.stdout)
    elif head.returncode != 1:
        raise ValueError('cannot verify Git HEAD')
    tracked = set()
    ancestors = set()
    for entry in b''.join(listings).split(b'\0'):
        if entry:
            path = Path(entry.decode('utf-8', errors='surrogateescape'))
            tracked.add(path.as_posix().casefold())
            ancestors.update(parent.as_posix().casefold() for parent in path.parents)
    return tracked, ancestors


def cache_file(path):
    """Match tool output by its location and file layout."""
    for parent in path.parents:
        name = parent.name.casefold()
        tail = path.relative_to(parent).as_posix().casefold()
        if name == '__pycache__':
            return '/' not in tail and tail.endswith('.pyc')
        if name == '.ruff_cache':
            return bool(re.fullmatch(r'[\d.]+/\d+', tail))
        if name == '.pytest_cache':
            return tail in {'v/cache/nodeids', 'v/cache/lastfailed', 'v/cache/stepwise'}
        if name == '.mypy_cache':
            return tail.endswith(('.meta.json', '.data.json'))
        if name == '.turbo':
            return bool(re.fullmatch(r'cache/[0-9a-f]+\.(tar\.zst|tar\.zst-meta\.json|json)', tail))
        if name == '.vite':
            return tail == 'deps/_metadata.json' or bool(re.fullmatch(r'deps/[^/]+\.js(?:\.map)?', tail))
        if name == 'cache' and parent.parent.name.casefold() == '.next':
            return tail.startswith('webpack/') and tail.endswith(('.pack', '.pack.gz', '.pack.br'))
    return False


def candidate(root, relative, git_paths, explicit=False):
    path = Path(relative)
    if path.anchor or not path.parts or any(
        part.endswith(('.', ' ')) or re.search(r'[<>:"|?*\x00-\x1f]', part) for part in path.parts
    ):
        raise ValueError('item must be a literal project-relative path')
    tracked, tracked_ancestors = git_paths
    if path.as_posix().casefold() in tracked_ancestors:
        raise ValueError('contains Git-tracked content')
    root_info = plain_stat(root)
    for part in reversed((path, *path.parents)):
        if part == Path('.'):
            continue
        if protected(part) or part.as_posix().casefold() in tracked:
            raise ValueError('protected path or Git-tracked content')
        full_part = root / part
        if plain_stat(full_part).st_dev != root_info.st_dev:
            raise ValueError('mounted filesystem')
        if any(os.path.lexists(full_part / marker) for marker in ('.git', '.hg', '.svn')):
            raise ValueError('nested repository')

    full_path = root / path
    directory = stat.S_ISDIR(plain_stat(full_path).st_mode)
    if full_path.resolve(strict=True).relative_to(root) != path:
        raise ValueError('resolved path differs from the selected path')
    if not directory and path.name.casefold() in PROJECT_MARKERS:
        raise ValueError('project configuration')
    if explicit and directory and path.name.casefold() not in CACHES | REVIEW_DIRS | {'.agent-tmp', '.codex-tmp'}:
        if not (path.name.casefold() == 'cache' and path.parent.name.casefold() == '.next'):
            raise ValueError('select a specific generated file or a known build directory')
    cache = not directory and cache_file(path)
    status = 'candidate' if cache else 'review'
    reason = 'recognized tool output' if cache else 'verify project or task provenance'

    digest = hashlib.sha256(str(root).encode('utf-8', errors='surrogatepass'))
    total = count = 0
    pending = [full_path]
    seen = set()
    while pending:
        entry = pending.pop()
        info = plain_stat(entry)
        if protected(entry) or info.st_dev != root_info.st_dev:
            raise ValueError('contains protected content or a mount point')
        identity = (info.st_dev, info.st_ino)
        record = (entry.relative_to(root).as_posix(), *identity, info.st_mode,
                  info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_nlink)
        digest.update(json.dumps(record).encode('ascii'))
        if stat.S_ISDIR(info.st_mode):
            pending.extend(sorted(entry.iterdir(), reverse=True))
        else:
            count += 1
            if info.st_ino == 0 or identity not in seen:
                total += info.st_size
                seen.add(identity)

    return dict(path=path.as_posix(), status=status, reason=reason, bytes=total, files=count,
                stamp=digest.hexdigest() if not directory and (cache or explicit) else None)


def scan(root, git_paths, task_items):
    report = dict(root=str(root), items=[], skipped=[])
    explicit = {Path(item).as_posix().casefold(): item for item in task_items}
    root_device = plain_stat(root).st_dev
    # Only expand known build/dependency roots when the caller selects one for inspection.
    expandable = REVIEW_DIRS | {'.agent-tmp', '.codex-tmp'}
    expand = {key for key in explicit if Path(key).name in expandable}
    cache_roots = set()

    def inspect(relative, is_explicit=False):
        try:
            report['items'].append(candidate(root, relative, git_paths, is_explicit))
        except (OSError, ValueError) as exc:
            reason = exc.strerror if isinstance(exc, OSError) else str(exc)
            report['skipped'].append(dict(path=relative, reason=reason))

    for key, item in explicit.items():
        if key not in expand:
            inspect(item, True)

    def walk_error(error):
        report['skipped'].append(dict(path=str(Path(error.filename).relative_to(root)), reason=error.strerror))

    for current, dirs, files in os.walk(root, onerror=walk_error):
        current = Path(current)
        if current != root and {'.git', '.hg', '.svn'} & {name.casefold() for name in dirs + files}:
            dirs.clear()
            continue
        for name in dirs[:]:
            path = current / name
            relative = path.relative_to(root).as_posix()
            try:
                if plain_stat(path).st_dev != root_device:
                    raise ValueError('mounted filesystem')
            except (OSError, ValueError):
                report['skipped'].append(dict(path=relative, reason='link, mount or unreadable directory'))
                dirs.remove(name)
                continue
            if protected(path):
                dirs.remove(name)
            elif name.casefold() in CACHES or (
                    name.casefold() == 'cache' and current.name.casefold() == '.next'):
                cache_roots.add(relative.casefold())
            elif name.casefold() in expandable:
                parents = {p.as_posix().casefold() for p in path.relative_to(root).parents}
                if relative.casefold() not in expand and not parents & expand:
                    inspect(relative)
                    dirs.remove(name)
        ancestors = {p.as_posix().casefold() for p in (current.relative_to(root), *current.relative_to(root).parents)}
        for name in files:
            path = current / name
            relative = path.relative_to(root).as_posix()
            if relative.casefold() in explicit:
                continue
            if ancestors & (cache_roots | expand) or path.suffix.casefold() in {'.tmp', '.temp', '.scratch'}:
                inspect(relative, bool(ancestors & expand))
    # Prefer the narrower, task-proven item when a wider scan hit contains it.
    item_paths = {Path(item['path'].casefold()) for item in report['items']}
    parents = {parent for path in item_paths for parent in path.parents}
    report['items'] = sorted((item for item in report['items'] if Path(item['path'].casefold()) not in parents),
                             key=lambda item: (-item['bytes'], item['path']))
    return report


def recycle_metadata(path):
    with path.open('rb') as source:
        raw = source.read(65564)
    if len(raw) < 28:
        return None
    version = struct.unpack_from('<Q', raw)[0]
    if version not in (1, 2):
        return None
    return raw[24 if version == 1 else 28:].decode('utf-16-le').split('\0', 1)[0]


class ChangedItem(ValueError):
    """The approved file is no longer eligible."""


def recycle(root, item, stamp):
    if os.name != 'nt':
        raise ValueError('recycle requires Windows')
    if not re.fullmatch(r'[0-9a-f]{64}', stamp):
        raise ValueError('provide the stamp from the approved scan')
    import pythoncom
    import win32api
    import win32con
    import win32security
    from win32com.shell import shell, shellcon

    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        sid = win32security.ConvertSidToStringSid(win32security.GetTokenInformation(token, win32security.TokenUser)[0])
    finally:
        token.Close()
    bin_path = Path(root.anchor) / '$RECYCLE.BIN' / sid
    if not bin_path.is_dir():
        raise ValueError('Windows Recycle Bin receipt directory is unavailable on this volume')
    shell.SHQueryRecycleBin(root.anchor)
    before = {path.name for path in bin_path.iterdir() if path.name.startswith('$I')}
    git_paths = tracked_paths(root)
    try:
        planned = candidate(root, item, git_paths, explicit=True)
    except (ValueError, FileNotFoundError) as exc:
        raise ChangedItem(str(exc)) from exc
    if planned['stamp'] != stamp:
        raise ChangedItem('approved file changed or is a directory')
    source = root / Path(planned['path'])
    expected = plain_stat(source)
    if not stat.S_ISREG(expected.st_mode):
        raise ChangedItem('expected a single regular file')

    operation = pythoncom.CoCreateInstance(
        shell.CLSID_FileOperation, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IFileOperation,
    )
    recycle_on_delete = 0x00080000  # FOFX_RECYCLEONDELETE (Windows 8+).
    operation.SetOperationFlags(recycle_on_delete | shellcon.FOF_ALLOWUNDO |
                                shellcon.FOF_WANTNUKEWARNING | shellcon.FOF_NO_CONNECTED_ELEMENTS)
    shell_item = shell.SHCreateItemFromParsingName(str(source), None, shell.IID_IShellItem)
    if shell_item.GetAttributes(shellcon.SFGAO_FOLDER) & shellcon.SFGAO_FOLDER:
        raise ChangedItem('selected item became a folder')
    operation.DeleteItem(shell_item, None)
    operation.PerformOperations()
    if operation.GetAnyOperationsAborted() or os.path.lexists(source):
        raise ValueError('Windows did not complete the recycle operation')

    for receipt in bin_path.glob('$I*'):
        if receipt.name in before:
            continue
        original = recycle_metadata(receipt)
        payload = receipt.with_name('$R' + receipt.name[2:])
        if original and Path(original) == source and payload.exists():
            recycled = plain_stat(payload)
            if os.path.samestat(expected, recycled) and expected.st_size == recycled.st_size:
                return dict(path=planned['path'], bytes=planned['bytes'], files=planned['files'], status='recycled')
    raise ValueError('original path is gone but its Recycle Bin entry could not be verified')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='mode', required=True)
    preview = commands.add_parser('scan')
    preview.add_argument('--root', required=True)
    preview.add_argument('--task-item', action='append', default=[])
    apply = commands.add_parser('recycle')
    apply.add_argument('--root', required=True)
    apply.add_argument('--item', required=True)
    apply.add_argument('--stamp', required=True)
    batch = commands.add_parser('recycle-list')
    batch.add_argument('--root', required=True)
    batch.add_argument('--approved', required=True, type=Path)
    batch.add_argument('--sha256', required=True)
    args = parser.parse_args()
    try:
        root = project_root(args.root)
        if args.mode == 'scan':
            result = scan(root, tracked_paths(root), args.task_item)
        elif args.mode == 'recycle':
            result = recycle(root, args.item, args.stamp)
        else:
            raw = args.approved.read_bytes()
            if hashlib.sha256(raw).hexdigest() != args.sha256.lower():
                raise ValueError('approval list changed')
            approved = json.loads(raw.decode('utf-8-sig'))
            if approved['root'] != str(root) or not isinstance(approved['files'], list):
                raise ValueError('approved list must identify the selected project and files')
            for row in approved['files']:
                if not isinstance(row['path'], str) or not re.fullmatch(r'[0-9a-f]{64}', row['stamp']):
                    raise ValueError('invalid approved file entry')
            for row in approved['files']:
                try:
                    receipt = recycle(root, row['path'], row['stamp'])
                except ChangedItem as exc:
                    receipt = dict(path=row['path'], status='skipped', reason=str(exc))
                print(json.dumps(receipt, ensure_ascii=False), flush=True)
            return 0
    except Exception as exc:
        print(f'sorry: {exc}', file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
