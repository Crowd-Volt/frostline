"""Put a file or a folder into a product in one step, readable for everybody.

Frostline's service reads the app as another user, so what lies in an app must be open to others, whatever the umask of the person who builds is. And no
other task of the build may find half of an output."""
import os
import shutil
import tempfile


def readable(path):
    paths = [path]
    if os.path.isdir(path) and not os.path.islink(path):
        paths += [os.path.join(root, name) for root, folders, files in os.walk(path) for name in folders + files]
    for one in paths:
        if not os.path.islink(one):
            mode = os.stat(one).st_mode & 0o7777
            wanted = mode | 0o444 | (0o111 if os.path.isdir(one) else 0)
            if mode != wanted:
                os.chmod(one, wanted)


def publish(source, out):
    out = os.path.abspath(out)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    work = tempfile.mkdtemp(prefix='.publish-', dir=os.path.dirname(out))
    try:
        made = os.path.join(work, 'new')
        if os.path.isdir(source):
            shutil.copytree(source, made, symlinks=True)
        else:
            shutil.copy2(source, made)
        readable(made)
        if os.path.isdir(out) and not os.path.islink(out):
            os.rename(out, os.path.join(work, 'old'))           # a folder does not replace another in one step
        os.rename(made, out)
    finally:
        shutil.rmtree(work, ignore_errors=True)
