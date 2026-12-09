"""Historical import alias; identity is owned by Java via browser_identity."""
import sys
from . import browser_identity
sys.modules[__name__] = browser_identity
