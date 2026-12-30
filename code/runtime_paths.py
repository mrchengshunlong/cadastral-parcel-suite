"""Resource and cache locations for source execution and portable builds."""
import os
from pathlib import Path
import sys


def resource_root():
    return Path(getattr(sys,'_MEIPASS',Path(__file__).resolve().parents[1]))


def cache_root():
    if getattr(sys,'frozen',False):
        return Path(os.environ.get('LOCALAPPDATA',str(Path.home())))/'宗地图工具/cache'
    return resource_root()/'output/.cache'
