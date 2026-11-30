"""Launcher-owned watchdog. Terminates only its verified game handle on failure.

No debugger commands, save writes, or process-name killing.
A failed termination may also close the verified owning debugger to release its
pending debug event. Unrelated debuggers and live healthy sessions are untouched.
The launch manifest and PID files bind the run; retained Windows process handles
and creation times prevent PID reuse from targeting an unrelated process.
"""
import argparse
import ctypes as c
from ctypes import wintypes as w
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import time

HERE = Path(__file__).resolve().parent
from portable_paths import DEBUGGER as DEFAULT_DEBUGGER
AV = re.compile(r'Access violation - code c0000005 \((?:first|second) chance\)', re.I)
RESTORE_STATES = {'BUILDING_RESTORE', 'RESTORING'}
NORMAL_EXIT_STATES = {'EXIT_SAVE_COMPLETE', 'EXIT_LAST_GOOD_SAVE_RETAINED',
                      'GAME_CLOSED_LAST_GOOD_SAVE_RETAINED'}
FATAL_MARKERS = frozenset({
    'LOCAL_MENU_SWITCHER_MISSING', 'LOCAL_MENU_CONTENT_MISSING',
    'LOCAL_TUTORIAL_FALLBACK_MENU_MISSING', 'LOCAL_TUTORIAL_FALLBACK_SWITCHER_MISSING',
    'LOCAL_TUTORIAL_FALLBACK_CONTENT_MISSING', 'ROSTER_STACK_MISMATCH',
    'ROSTER_THREAD_MISMATCH', 'ROSTER_NO_GAME_INSTANCE', 'ROSTER_PLATFORM_FAILED',
    'ROSTER_WIDGET_MISMATCH', 'ROSTER_BOOTFLOW_CONTROLLER_MISSING',
    'LOCAL_CITY_NO_GAME_INSTANCE', 'LOCAL_CITY_URL_NOT_READY',
    'PROFILE_NULL_NATIVE_ARGUMENT', 'PROFILE_STACK_MISMATCH',
})


def timestamp(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()


def failure_reason(status, game_pid, now, timeout, av_seen, worker_dead_for, fatal_marker=None):
    """Pure decision function; missing/old status alone is never fatal."""
    if av_seen:
        return 'NATIVE_ACCESS_VIOLATION'
    if fatal_marker in FATAL_MARKERS:
        return 'NATIVE_BRIDGE_PAUSED'
    status = status if status and status.get('gamePid') in (None, game_pid) else None
    if status:
        state = status.get('state')
        if state == 'FAILED':
            return 'SAVE_WORKER_FAILED'
        if state in RESTORE_STATES or state == 'WAITING_FOR_TRAVEL':
            try:
                if state == 'WAITING_FOR_TRAVEL' and now - timestamp(status['at']) >= 180:
                    return 'TRAVEL_TIMEOUT'
                if now - timestamp(status['at']) > timeout:
                    if state in RESTORE_STATES:return 'RESTORE_TIMEOUT'
            except (ValueError, KeyError, TypeError):
                pass
    grace = 30 if status and status.get('state') in NORMAL_EXIT_STATES else 5
    if worker_dead_for is not None and worker_dead_for >= grace:
        return 'SAVE_WORKER_EXITED'
    return None


class Process:
    def __init__(self, pid, terminate=False):
        self.pid = int(pid)
        self.k = c.WinDLL('kernel32', use_last_error=True)
        self.k.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
        self.k.OpenProcess.restype = w.HANDLE
        self.k.CloseHandle.argtypes = [w.HANDLE]
        self.k.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
        self.k.WaitForSingleObject.restype = w.DWORD
        self.k.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, c.POINTER(w.DWORD)]
        self.k.GetProcessTimes.argtypes = [w.HANDLE] + [c.POINTER(w.FILETIME)] * 4
        self.k.TerminateProcess.argtypes = [w.HANDLE, w.UINT]
        self.h = self.k.OpenProcess(0x100000 | 0x1000 | (1 if terminate else 0), False, self.pid)
        if not self.h:
            raise c.WinError(c.get_last_error())
        self.may_terminate = terminate
        try:
            self.original = self.identity()
        except Exception:
            self.close()
            raise

    def identity(self):
        path = c.create_unicode_buffer(32768)
        size = w.DWORD(len(path))
        if not self.k.QueryFullProcessImageNameW(self.h, 0, path, c.byref(size)):
            raise c.WinError(c.get_last_error())
        created, exited, kernel, user = (w.FILETIME() for _ in range(4))
        if not self.k.GetProcessTimes(self.h, *[c.byref(x) for x in (created, exited, kernel, user)]):
            raise c.WinError(c.get_last_error())
        class Basic(c.Structure):
            _fields_ = [('Reserved1', c.c_void_p), ('PebBaseAddress', c.c_void_p),
                        ('Reserved2', c.c_void_p * 2), ('UniqueProcessId', c.c_size_t),
                        ('InheritedFromUniqueProcessId', c.c_size_t)]
        info = Basic()
        nt = c.WinDLL('ntdll')
        nt.NtQueryInformationProcess.argtypes = [w.HANDLE, w.ULONG, c.c_void_p, w.ULONG, c.c_void_p]
        nt.NtQueryInformationProcess.restype = c.c_long
        if nt.NtQueryInformationProcess(self.h, 0, c.byref(info), c.sizeof(info), None) != 0:
            raise OSError('Cannot validate process parent')
        ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
        return {'pid': int(info.UniqueProcessId), 'parentPid': int(info.InheritedFromUniqueProcessId),
                'path': str(Path(path.value).resolve()), 'createdTicks': ticks,
                'createdAt': ticks / 10_000_000 - 11644473600}

    def alive(self):
        return self.k.WaitForSingleObject(self.h, 0) == 258

    def terminate_validated(self):
        if not self.may_terminate or not self.alive():
            return False
        if self.identity() != self.original:
            raise ValueError('Game identity changed; refusing termination')
        if not self.k.TerminateProcess(self.h, 0xe0000001):
            raise c.WinError(c.get_last_error())
        return self.k.WaitForSingleObject(self.h, 5000) == 0

    def wait_exited(self, milliseconds=5000):
        return self.k.WaitForSingleObject(self.h, milliseconds) == 0

    def close(self):
        if self.h:
            self.k.CloseHandle(self.h)
            self.h = None


def stop_failed_session(game, debugger):
    """Release a dead debuggee held by an unprocessed debugger event.

    Call only after main validated both retained handles against this run.
    A failed ownership check or failed termination request never kills a debugger.
    """
    if game.original['parentPid'] != debugger.original['pid']:
        raise ValueError('Debugger does not own failed game')
    if game.terminate_validated():
        return True
    if not game.alive():
        return True
    debugger.terminate_validated()
    return game.wait_exited(5000)


def validate_identity(info, path, started, *, parent=None):
    if not Path(info['path']).samefile(path):
        raise ValueError('Unexpected process executable')
    if not started - 5 <= info['createdAt'] <= started + 180:
        raise ValueError('Process creation time is outside this launch')
    if parent is not None and info['parentPid'] != parent:
        raise ValueError('Game is not a child of this launch debugger')


def read_json(path):
    try:
        return json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return None


def find_game_pid(debugger_pid, expected_game):
    """Find only the expected executable's direct child of this debugger."""
    k = c.WinDLL('kernel32', use_last_error=True)
    class Entry(c.Structure):
        _fields_ = [('dwSize', w.DWORD), ('cntUsage', w.DWORD), ('pid', w.DWORD),
                    ('heap', c.c_size_t), ('module', w.DWORD), ('threads', w.DWORD),
                    ('parent', w.DWORD), ('priority', w.LONG), ('flags', w.DWORD),
                    ('exe', w.WCHAR * 260)]
    k.CreateToolhelp32Snapshot.argtypes = [w.DWORD, w.DWORD]
    k.CreateToolhelp32Snapshot.restype = w.HANDLE
    k.Process32FirstW.argtypes = [w.HANDLE, c.POINTER(Entry)]
    k.Process32NextW.argtypes = k.Process32FirstW.argtypes
    k.CloseHandle.argtypes = [w.HANDLE]
    snap = k.CreateToolhelp32Snapshot(2, 0)
    if snap == c.c_void_p(-1).value:
        raise c.WinError(c.get_last_error())
    candidates = []
    try:
        row = Entry(); row.dwSize = c.sizeof(row)
        more = k.Process32FirstW(snap, c.byref(row))
        while more:
            if row.parent == debugger_pid and row.exe.lower() == expected_game.name.lower():
                try:
                    process = Process(row.pid)
                    try:
                        if Path(process.original['path']).samefile(expected_game):
                            candidates.append(row.pid)
                    finally:process.close()
                except OSError:
                    pass  # A candidate can exit during read-only enumeration.
            more = k.Process32NextW(snap, c.byref(row))
    finally:k.CloseHandle(snap)
    if len(candidates) > 1:
        raise ValueError('More than one expected game child; refusing to choose')
    return candidates[0] if candidates else None


def open_worker(pid):
    try:
        return Process(pid)
    except OSError as exc:
        if getattr(exc, 'winerror', None) in (87, 1168):
            return None  # PID no longer exists. The game is still validated independently.
        raise  # Access denial is not evidence that the worker exited.


def claim_alert(run, reason):
    """Persistently claim the one error dialog, including guard restarts."""
    try:
        with (run / 'guard-alert.json').open('x', encoding='utf-8') as stream:
            json.dump({'reason': reason, 'at': datetime.now(timezone.utc).isoformat()}, stream)
        return True
    except FileExistsError:
        return False
    except OSError:
        # Lock still excludes concurrent dialogs if storage is unavailable.
        return True


def fatal_marker_in(text):
    # CDB echoes full startup breakpoint commands containing these strings.
    # Only a standalone emitted marker is evidence the error branch executed.
    return next((line.strip() for line in text.splitlines() if line.strip() in FATAL_MARKERS), None)


def write_status(run, state, **extra):
    try:
        (run / 'guard-status.json').write_text(json.dumps(dict(
            state=state, at=datetime.now(timezone.utc).isoformat(), guardPid=os.getpid(), **extra),
            ensure_ascii=False, indent=2), encoding='utf-8')
    except OSError:
        pass  # A full disk must not disable the process guard.


def show_error(run, reason, stopped):
    if not claim_alert(run, reason):
        return
    labels = {'NATIVE_ACCESS_VIOLATION': 'Произошла ошибка игрового движка.',
              'SAVE_WORKER_FAILED': 'Остановился локальный загрузчик сохранения.',
              'SAVE_WORKER_EXITED': 'Локальный загрузчик сохранения неожиданно завершился.',
              'RESTORE_TIMEOUT': 'Загрузка локального сохранения не завершилась вовремя.',
              'TRAVEL_TIMEOUT': 'Загрузка игровой карты не завершилась вовремя.',
              'NATIVE_BRIDGE_PAUSED': 'Локальный переход остановлен из-за ошибки подготовки.'}
    text = labels.get(reason, 'Не удалось проверить безопасный запуск локальной игры.')
    text += '\n\n' + ('Игра закрыта, чтобы не оставаться зависшей.' if stopped else
                         'Игра не была закрыта автоматически. Закройте её вручную.')
    text += '\nФайлы сохранений не изменены. Затем запустите игру ярлыком ещё раз.'
    text += '\n\nДиагностика: ' + str(run)
    user = c.WinDLL('user32', use_last_error=True)
    user.MessageBoxW.argtypes = [w.HWND, w.LPCWSTR, w.LPCWSTR, w.UINT]
    user.MessageBoxW(None, text, 'Hunger: локальная игра остановлена', 0x10 | 0x10000)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--run', type=Path, required=True)
    parser.add_argument('--debugger', type=int, required=True)
    parser.add_argument('--worker', type=int, required=True)
    parser.add_argument('--worker-started', type=float)
    parser.add_argument('--game', type=int)
    parser.add_argument('--expected-game', type=Path, required=True)
    parser.add_argument('--expected-debugger', type=Path, default=DEFAULT_DEBUGGER)
    parser.add_argument('--expected-worker', type=Path, default=Path(sys.executable))
    parser.add_argument('--timeout', type=float, default=100)
    args = parser.parse_args()
    run = args.run.resolve()
    if run.parent != (HERE / 'runs').resolve() or not run.is_dir():
        raise ValueError('Guard only accepts a direct run directory owned by this launcher')
    if args.timeout < 100:
        raise ValueError('Restore timeout must be at least 100 seconds')
    import msvcrt
    lock = (run / 'guard.lock').open('a+b')
    lock.seek(0); lock.write(b'1'); lock.flush(); lock.seek(0)
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        lock.close()
        return  # One guard and at most one dialog per running session.
    processes = []
    try:
        write_status(run, 'WAITING_FOR_LAUNCH_RECORDS')
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            manifest = read_json(run / 'result.json')
            try:
                worker_pid = int((run / 'save-worker.pid').read_text(encoding='utf-8-sig').strip())
            except (OSError, ValueError):
                time.sleep(.5)
                continue
            try:
                game_pid = int((run / 'game.pid').read_text(encoding='utf-8-sig').strip())
            except (OSError, ValueError):
                game_pid = args.game or find_game_pid(args.debugger, args.expected_game)
            current_status = read_json(run / 'persistence-status.json')
            if not game_pid and current_status and current_status.get('state') in NORMAL_EXIT_STATES:
                write_status(run, 'GAME_CLOSED')
                return
            if manifest and game_pid:
                break
            time.sleep(.5)
        else:
            write_status(run, 'VALIDATION_FAILED', error='Launch records did not become available')
            show_error(run, 'VALIDATION_FAILED', False)
            return
        if worker_pid != args.worker or manifest['debuggerPid'] != args.debugger:
            raise ValueError('Launch manifest/PID mismatch')
        if args.game is not None and game_pid != args.game:
            raise ValueError('Game PID differs from launch record')
        if Path(manifest['run']).resolve() != run:
            raise ValueError('Manifest belongs to a different run')
        if current_status and current_status.get('state') in NORMAL_EXIT_STATES:
            if find_game_pid(args.debugger, args.expected_game) is None:
                write_status(run, 'GAME_CLOSED')
                return
        started = timestamp(manifest['started'])
        debugger = Process(args.debugger, terminate=True); processes.append(debugger)
        validate_identity(debugger.original, args.expected_debugger, started)
        worker = open_worker(args.worker)
        if worker is not None:
            processes.append(worker)
            validate_identity(worker.original, args.expected_worker,
                              args.worker_started if args.worker_started is not None else started)
        game = Process(game_pid, terminate=True); processes.append(game)
        validate_identity(game.original, args.expected_game, started, parent=args.debugger)
        write_status(run, 'ARMED', game=game.original, worker=worker.original if worker else
                     {'pid': args.worker, 'alreadyExited': True}, debugger=debugger.original)
        dead_since = None
        av_seen = False
        fatal_marker = None
        offset = 0
        carry = ''
        log = run / 'cdb.log'
        while game.alive():
            now = time.monotonic()
            dead_since = None if worker is not None and worker.alive() else (dead_since if dead_since is not None else now)
            try:
                with log.open('rb') as stream:
                    length = stream.seek(0, 2)
                    if length < offset:
                        offset = 0
                    stream.seek(offset)
                    chunk = stream.read(262144)
                    offset = stream.tell()
                text = carry + chunk.decode('utf-8', errors='replace')
                av_seen = av_seen or bool(AV.search(text))
                fatal_marker = fatal_marker or fatal_marker_in(text)
                carry = text[-256:]
            except OSError:
                pass
            reason = failure_reason(read_json(run / 'persistence-status.json'), game_pid,
                                    time.time(), args.timeout, av_seen,
                                    None if dead_since is None else now - dead_since, fatal_marker)
            if reason:
                stopped = False
                try:
                    stopped = stop_failed_session(game, debugger)
                    write_status(run, 'GAME_STOPPED' if stopped else 'STOP_NOT_CONFIRMED',
                                 reason=reason, marker=fatal_marker, game=game.original)
                except Exception as exc:
                    write_status(run, 'STOP_FAILED', reason=reason, error=repr(exc), game=game.original)
                show_error(run, reason, stopped)
                return
            time.sleep(.5)
        write_status(run, 'GAME_CLOSED', game=game.original)
    except Exception as exc:
        # A failed ownership check never grants permission to terminate a PID.
        write_status(run, 'VALIDATION_FAILED', error=repr(exc))
        show_error(run, 'VALIDATION_FAILED', False)
    finally:
        for process in reversed(processes):
            process.close()
        lock.close()


if __name__ == '__main__':
    main()
