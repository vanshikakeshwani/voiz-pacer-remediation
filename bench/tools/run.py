import sys, os, runpy
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ist_shim  # noqa
sys.path.insert(0, os.getcwd())
mod = sys.argv[1]; sys.argv = [mod] + sys.argv[2:]
if mod == "pytest":
    import pytest; sys.exit(pytest.main(sys.argv[1:]))
runpy.run_module(mod, run_name="__main__", alter_sys=True)
