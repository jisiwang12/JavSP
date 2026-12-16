"""Stage sidecars and move media without replacing existing videos."""
import errno
import logging
import os
import shutil
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

log = logging.getLogger('filemove')
_publish = threading.Lock()


def move_exclusive(src, dst):
    src, dst = Path(src), Path(dst)
    if src.is_symlink() or not src.is_file():
        raise ValueError(f'非普通源文件: {src}')
    try:
        if os.name == 'nt':
            os.rename(src, dst)  # Windows rejects an existing destination.
            return
        os.link(src, dst)
    except OSError as exc:
        if exc.errno not in (errno.EXDEV, errno.EPERM, errno.EOPNOTSUPP) and getattr(exc, 'winerror', None) != 17:
            raise
        writer = dst.open('xb')
        try:
            with writer, src.open('rb') as reader:
                shutil.copyfileobj(reader, writer, 1024 * 1024)
                writer.flush()
                os.fsync(writer.fileno())
                if dst.stat().st_size != src.stat().st_size:
                    raise IOError(f'复制大小不符: {dst}')
            shutil.copystat(src, dst)
        except BaseException:
            dst.unlink()
            raise
    try:
        src.unlink()
    except BaseException:
        dst.unlink()
        raise


def targets(movie):
    if not movie.basename or Path(movie.basename).name != movie.basename:
        raise ValueError('文件名必须是单个路径组件')
    for index, src in enumerate(movie.files, 1):
        part = f'-CD{index}' if len(movie.files) > 1 else ''
        yield Path(movie.save_dir) / (movie.basename + part + Path(src).suffix)


def rename_files(movie):
    moved = []
    try:
        for src, dst in zip(movie.files, targets(movie)):
            move_exclusive(src, dst)
            moved.append((src, dst))
            log.info('移动文件 %s -> %s', src, dst)
    except BaseException:
        for src, dst in reversed(moved):
            try:
                move_exclusive(dst, src)
            except Exception:
                log.exception('回滚失败，请检查 %s -> %s', dst, src)
        raise
    movie.new_paths = [str(dst) for _, dst in moved]
    for parent in {Path(src).parent for src, _ in moved}:
        try:
            parent.rmdir()
        except OSError:
            pass


@contextmanager
def stage(movie, move):
    """Only remove our own temporary files. Serialize publication and rollback."""
    root = Path(movie.save_dir)
    root.parent.mkdir(parents=True, exist_ok=True)
    created = False
    try:
        root.mkdir()
        created = True
    except FileExistsError:
        if not root.is_dir():
            raise
    fields = ('nfo_file', 'poster_file', 'fanart_file')
    try:
        with tempfile.TemporaryDirectory(dir=root, prefix='.jsp-') as tmp:
            movie.save_dir = tmp
            for field in fields:
                setattr(movie, field, str(Path(tmp) / Path(getattr(movie, field)).name))
            movie.new_paths = list(map(str, targets(movie))) if move else list(movie.files)
            yield
            for field in fields:
                if not Path(getattr(movie, field)).is_file():
                    raise IOError(f'未生成文件: {field}')
            movie.save_dir = str(root)
            with _publish:
                published = []
                backups = Path(tmp) / '.backup'
                files = list(Path(tmp).iterdir())
                backups.mkdir()
                try:
                    for file in files:
                        dest = root / file.name
                        backup = None
                        if dest.is_symlink() or not file.is_file():
                            raise FileExistsError(dest)
                        if dest.exists():
                            backup = backups / file.name
                            shutil.copy2(dest, backup)
                        os.replace(file, dest)
                        published.append((dest, backup))
                    if move:
                        movie.rename_files()
                except BaseException:
                    for dest, backup in reversed(published):
                        try:
                            if backup:
                                os.replace(backup, dest)
                            else:
                                dest.unlink()
                        except OSError:
                            log.exception('恢复失败: %s', dest)
                            if backup:
                                os.replace(backup, root / (Path(tmp).name + '-' + dest.name))
                    raise
    finally:
        movie.save_dir = str(root)
        for field in fields:
            setattr(movie, field, str(root / Path(getattr(movie, field)).name))
        if created:
            try:
                root.rmdir()
            except OSError:
                pass
