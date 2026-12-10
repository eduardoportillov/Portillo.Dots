"""Read or update host=path entries without rewriting unrelated lines."""
import fcntl
import os
from pathlib import Path
import sys
import tempfile


def entry(line):
    host, sep, path = line.partition(b'=')
    host, path = host.strip(), path.strip()
    if sep and host and path and not host.startswith(b'#'):
        return host, path
    return None, None


def main(action, filename, host='', path='', source='local'):
    file = Path(filename)
    if action not in ('list', 'count', 'save', 'delete'):
        sys.exit('Invalid host file operation')
    if '\n' in host + path or (path and not path.strip()):
        sys.exit('Invalid host or path')
    host, path = os.fsencode(host).strip(), os.fsencode(path).strip()
    if action != 'list' and (not host or host.startswith(b'#') or b'=' in host
                             or b'|' in host + path or (action == 'save' and not path)):
        sys.exit('Invalid host or path')

    # Lock the parent, which stays in place when concurrent writers replace the file.
    directory = os.open(file.parent, os.O_RDONLY)
    try:
        if action in ('save', 'delete'):
            fcntl.flock(directory, fcntl.LOCK_EX)
        try:
            with file.open('rb') as stream:
                lines = stream.readlines()
        except FileNotFoundError:
            lines = []
        kept = []
        matches = 0
        for line in lines:
            key, value = entry(line)
            if key and (not host or key == host) and (not path or value == path):
                matches += 1
                if action == 'list':
                    sys.stdout.buffer.write(b'|'.join((key, value, os.fsencode(source))) + b'\n')
                if action == 'delete':
                    continue
            kept.append(line)
        if action == 'count':
            print(matches)
        if action == 'save' and not matches:
            if kept and not kept[-1].endswith(b'\n'):
                kept.append(b'\n')
            kept.append(host + b'=' + path + b'\n')
        elif action != 'delete' or not matches:
            return
        with tempfile.NamedTemporaryFile(dir=file.parent, delete=False) as stream:
            temp = Path(stream.name)
            try:
                stream.writelines(kept)
                stream.flush()
                os.replace(temp, file)
            finally:
                temp.unlink(missing_ok=True)
    finally:
        os.close(directory)


if __name__ == '__main__':
    main(*sys.argv[1:])
