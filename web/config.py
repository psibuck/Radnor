"""Settings for the web app, read from environment variables with safe defaults.

Defaults point at the TEST copy of the sheet. Switching to the real sheet is a
deliberate change of RADNOR_SHEET_ID on cutover day.
"""
import os
from pathlib import Path

TEST_SHEET_ID = "1m_ID-reRvR9YLl3vfMTZ3HB8WEFPGdPSy6jBc-ymORc"

SHEET_ID = os.environ.get("RADNOR_SHEET_ID", TEST_SHEET_ID)
KEY_PATH = Path(os.environ.get(
    "RADNOR_KEY_PATH", Path.home() / ".radnor" / "service-account.json"))
DB_PATH = Path(os.environ.get(
    "RADNOR_DB_PATH", Path(__file__).resolve().parent.parent / "data" / "radnor.db"))

# First day of the season for the Tuesday checklist. Default: the earliest session.
SEASON_START = os.environ.get("RADNOR_SEASON_START") or None

TRAINING_TAB = "Training"
PLAYERS_TAB = "Player Tracking"
