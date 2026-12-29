from __future__ import annotations

import argparse
import json
import logging
import os
import re
import secrets
import signal
import sqlite3
import subprocess
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

class AIConfigError(RuntimeError):
    pass


class AIRequestError(RuntimeError):
    pass


class GMTurnBusyError(RuntimeError):
    pass


class PendingGMReplyError(ValueError):
    pass


class IdempotencyConflictError(RuntimeError):
    pass


class CampaignAlreadyExistsError(RuntimeError):
    pass
