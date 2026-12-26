"""How this package starts its own modules in another Python, whatever the current folder holds.

`python -m` looks into the current folder first, and then into PYTHONPATH. A file there with the name of a module would run
in place of the module: another `tracecad` could judge a simulation.
"""

import site
import sys
from pathlib import Path

_PACKAGE = str(Path(__file__).resolve().parent)
_START = """
import importlib.util, os, runpy, sys
package, own_libraries, name = sys.argv[1:4]
spec = importlib.util.spec_from_file_location("tracecad", os.path.join(package, "__init__.py"), submodule_search_locations=[package])
sys.modules["tracecad"] = module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
sys.path += [own_libraries] if own_libraries else []
sys.argv[1:4] = []
runpy.run_module(name, run_name="__main__", alter_sys=True)
"""


def module_command(name: str, *arguments: str) -> list[str]:
    """The command that runs a module of the very package that runs here.

    Libraries come from the installation of this Python, or from what its user installed. No setting of Python in the
    environment counts.
    """
    own_libraries = site.getusersitepackages() if site.ENABLE_USER_SITE else ""
    return [sys.executable, "-I", "-c", _START, _PACKAGE, own_libraries, name, *arguments]
