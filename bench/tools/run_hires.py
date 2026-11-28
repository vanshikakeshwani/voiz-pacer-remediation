# Same as run.py, plus: request 1 ms Windows timer resolution so asyncio's tiny sim sleeps
# are ~1 ms real (comparable to Linux epoll) instead of ~15.6 ms. Repo code is untouched.
import ctypes, sys, os
if sys.platform == "win32":
    ctypes.windll.winmm.timeBeginPeriod(1)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
exec(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "run.py")).read())
