"""Keep the tests' log lines out of the app's real log (data/autocheatdeck.log)."""

import logging

from autocheatdeck import log

log._logger = logging.getLogger("autocheatdeck")
log._logger.addHandler(logging.NullHandler())
log._logger.propagate = False
