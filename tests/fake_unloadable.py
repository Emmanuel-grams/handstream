"""A backend that cannot load: like Handstream 0.1.0's phone code in the installed app, where a library
looked up its own version when it loaded and the build had left that out."""

from importlib.metadata import version

version("no-such-package-handstream-tests")
