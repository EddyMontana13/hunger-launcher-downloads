"""Start the local debugger with a private, hidden, interactive console.

Its command prompt must retain a console input buffer after the launcher exits;
inheriting the launcher pipe makes cdb exit on EOF at the first restore pause.
"""
import argparse
import subprocess


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--cwd', required=True)
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command
    if command and command[0] == '--':
        command = command[1:]
    if not command:
        parser.error('Debugger command is required')
    startup = subprocess.STARTUPINFO()
    startup.dwFlags = subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = subprocess.SW_HIDE
    child = subprocess.Popen(command, cwd=args.cwd, close_fds=True,
                             creationflags=subprocess.CREATE_NEW_CONSOLE,
                             startupinfo=startup)
    print(child.pid)


if __name__ == '__main__':
    main()
