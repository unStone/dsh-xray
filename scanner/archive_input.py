import dataclasses
import re
import subprocess
import tarfile

CODE_EXT = ('.ts', '.tsx', '.js', '.mjs', '.cjs', '.vue', '.svelte')
METADATA = {'package.json', '.npmignore', '.gitignore'}
DEV_DIR_RE = re.compile(
    r"(^|/)(tests?|__tests__|e2e|spec|specs|fixtures?|mocks?|examples?|docs?|website|\.github)(/|$)")
DEV_FILE_RE = re.compile(r"\.(test|spec|stories)\.[a-z]+$|\.d\.ts$")
VENDOR_DIR_RE = re.compile(r"(^|/)(lib|dist|build|vendor|bundle|out|_output)(/|$)")
MAX_FILES = 600
MAX_FILE_SIZE = 1024 * 1024
MAX_CODE_BYTES = 32 * 1024 * 1024
MAX_BYTES_READ = 400 * 1024 * 1024
MAX_ENTRIES = 100000
IO_BUFSIZE = 65536


@dataclasses.dataclass
class ScanInput:
    files: dict
    entries: list
    notes: list


def _code_priority(path):
    """Priority tier for code-file budgeting (lower number = higher priority).

    0: authored runtime source and candidate tooling (src/, tools/, scripts/, root code)
    1: vendor / build output (lib/, dist/, build/) -- still carries runtime signals
    2: dev / tests / docs / fixtures / .d.ts -- must never crowd out runtime code
    """
    if DEV_DIR_RE.search(path) or DEV_FILE_RE.search(path):
        return 2
    if VENDOR_DIR_RE.search(path):
        return 1
    return 0


def read_archive(stream):
    files, entries, notes = {}, [], []
    read = code_bytes = code_count = omitted = 0
    # Streaming priority buckets so tests/docs/fixtures arriving earlier in tar
    # order can be evicted in favor of runtime source files when caps hit.
    kept = ([], [], [])
    kept_bytes = [0, 0, 0]
    archive_root = None
    with tarfile.open(fileobj=stream, mode='r|gz', bufsize=IO_BUFSIZE) as archive:
        for member in archive:
            raw = member.name.rstrip('/')
            parts = raw.split('/')
            if raw.startswith('/') or '\\' in raw or '\0' in raw or '..' in parts:
                raise ValueError(f'Unsafe archive path: {member.name!r}')
            if not parts or not parts[0]:
                raise ValueError('Archive has no repository root')
            if archive_root is None:
                archive_root = parts[0]
            if parts[0] != archive_root:
                raise ValueError(f'Archive has multiple roots: {archive_root!r}, {parts[0]!r}')
            if len(parts) == 1:
                continue
            clean = [p for p in parts[1:] if p and p != '.']
            if not clean:
                continue
            if any(p in ('.git', 'node_modules') for p in clean):
                continue
            path = '/'.join(clean)
            read += member.size
            if read > MAX_BYTES_READ or len(entries) >= MAX_ENTRIES:
                raise ValueError(f'Archive metadata incomplete: byte/path budget exceeded at {path}')
            if not member.isfile() and not member.isdir():
                if member.islnk():
                    raise ValueError(f'Unsupported hard link in archive: {path}')
                continue
            entries.append({'path': path, 'type': 'directory' if member.isdir() else 'file'})
            if not member.isfile():
                continue
            base = clean[-1]
            metadata = base in METADATA
            code = path.endswith(CODE_EXT)
            skill = base.upper() == 'SKILL.MD'
            if not (metadata or code or skill):
                continue
            if metadata and member.size > MAX_FILE_SIZE:
                raise ValueError(f'Archive metadata too large: {path} ({member.size} bytes)')
            if not metadata and member.size > MAX_FILE_SIZE:
                omitted += 1
                continue
            prio = 0
            fits = True
            if code:
                prio = _code_priority(path)
                fits = code_count < MAX_FILES and code_bytes + member.size <= MAX_CODE_BYTES
                if not fits:
                    evict_count = sum(len(kept[p]) for p in range(prio + 1, 3))
                    evict_bytes = sum(kept_bytes[p] for p in range(prio + 1, 3))
                    can_evict = (
                        member.size <= MAX_CODE_BYTES
                        and (code_count - evict_count) < MAX_FILES
                        and (code_bytes - evict_bytes) + member.size <= MAX_CODE_BYTES
                    )
                    if not can_evict:
                        omitted += 1
                        continue
            extracted = archive.extractfile(member)
            data = extracted.read() if extracted is not None else b''
            try:
                text = data.decode('utf-8')
            except UnicodeDecodeError as error:
                if metadata:
                    raise ValueError(f'Archive metadata is not UTF-8: {path}') from error
                omitted += 1
                continue
            if code:
                if not fits:
                    for lower in range(2, prio, -1):
                        bucket = kept[lower]
                        while bucket and (code_count >= MAX_FILES or code_bytes + member.size > MAX_CODE_BYTES):
                            ev_path, ev_size = bucket.pop()
                            del files[ev_path]
                            kept_bytes[lower] -= ev_size
                            code_count -= 1
                            code_bytes -= ev_size
                            omitted += 1
                kept[prio].append((path, member.size))
                kept_bytes[prio] += member.size
                code_count += 1
                code_bytes += member.size
            files[path] = text
    if omitted:
        notes.append(f'{omitted} source file(s) omitted by size/count/encoding limits; tool count is incomplete')
    if not any(path.endswith(CODE_EXT) or path.rsplit('/', 1)[-1] == 'package.json' or
               path.rsplit('/', 1)[-1].upper() == 'SKILL.MD' for path in files):
        raise ValueError('no scannable code')
    return ScanInput(files, entries, notes)


def fetch_files(full_name, branch=None):
    refs = [f'refs/heads/{b}' for b in dict.fromkeys(filter(None, [branch, 'main', 'master']))]
    failures = []
    for ref in refs:
        process = subprocess.Popen(['curl', '-sSL', '--connect-timeout', '20', '--max-time', '120', '--fail',
                                    f'https://codeload.github.com/{full_name}/tar.gz/{ref}'],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=IO_BUFSIZE)
        try:
            try:
                result = read_archive(process.stdout)
            except (tarfile.TarError, EOFError, OSError) as error:
                process.stdout.close()
                if process.poll() is None:
                    process.terminate()
                process.wait(timeout=10)
                detail = process.stderr.read(1000).decode(errors='replace').strip()
                failures.append(f'{ref}: {error}; curl exited {process.returncode}: {detail}')
                continue
            process.stdout.close()
            code = process.wait(timeout=10)
            if code:
                failures.append(f'{ref}: curl exited {code}')
                continue
            return result
        finally:
            if not process.stdout.closed:
                process.stdout.close()
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)
            process.stderr.close()
    raise ValueError(f'download failed for {full_name}: {"; ".join(failures)}')
