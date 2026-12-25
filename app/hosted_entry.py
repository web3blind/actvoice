"""One trusted-proxy ASGI worker per paid provider. Never import the free queue."""
import os
from pathlib import Path
import stat


def state_root():
    root = Path(os.environ['ACTVOICE_PAID_STATE'])
    info = root.lstat()
    if (not root.is_absolute() or root.resolve() != root or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700):
        raise RuntimeError('Private provider state required')
    os.umask(0o077)
    return root


def nosana():
    from app.nosana_hosted import create_app
    return create_app(state_root())


def chutes():
    from app.chutes_hosted import create_app
    root = state_root()
    os.environ['ACTVOICE_CHUTES_BYOK_STATE'] = str(root)
    os.environ['ACTVOICE_CHUTES_BYOK_ENABLE'] = '1'
    return create_app()
