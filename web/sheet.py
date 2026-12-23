"""Reading from and writing to the Google Sheet, in the sheet's existing format.

Training tab: Date | Type | Count (formula) | "Name, Name, ..."
"""
from dataclasses import dataclass
from datetime import date, datetime

from web import config

NO_TRAINING = "NO TRAINING"


def parse_uk_date(text: str) -> str:
    """'15/12/2026' -> '2026-12-15'."""
    return datetime.strptime(text.strip(), "%d/%m/%Y").date().isoformat()


def to_uk_date(iso: str) -> str:
    return date.fromisoformat(iso).strftime("%d/%m/%Y")


def split_names(cell: str) -> list[str]:
    return [n.strip() for n in cell.split(",") if n.strip()]


def count_formula(row: int) -> str:
    return f'=LEN(D{row})-LEN(SUBSTITUTE(D{row}, ",", ""))+1'


@dataclass
class TrainingRow:
    date: str          # ISO
    type: str
    names: list[str]
    cancelled: bool
    row: int = 0       # sheet row number (1 = header)


@dataclass
class PlayerRow:
    name: str
    team: str | None
    join_date: str | None


def parse_training(values: list[list[str]]) -> list[TrainingRow]:
    """Parse Training tab values (header row included)."""
    rows = []
    for number, r in enumerate(values[1:], start=2):
        r = (r + ["", "", "", ""])[:4]
        if not r[0].strip():
            continue
        cancelled = r[2].strip().upper() == NO_TRAINING
        rows.append(TrainingRow(parse_uk_date(r[0]), r[1].strip(),
                                [] if cancelled else split_names(r[3]), cancelled, number))
    return rows


def parse_players(values: list[list[str]]) -> list[PlayerRow]:
    """Parse Player Tracking A:C values (header row included)."""
    out = []
    for r in values[1:]:
        r = (r + ["", "", ""])[:3]
        if not r[0].strip():
            continue
        out.append(PlayerRow(r[0].strip(), r[1].strip() or None,
                             parse_uk_date(r[2]) if r[2].strip() else None))
    return out


class Sheet:
    def __init__(self, sheet_id=config.SHEET_ID, key_path=config.KEY_PATH):
        import gspread  # imported here so tests don't need credentials
        self._book = gspread.service_account(filename=str(key_path)).open_by_key(sheet_id)

    def training(self) -> list[TrainingRow]:
        return parse_training(self._book.worksheet(config.TRAINING_TAB).get_all_values())

    def players(self) -> list[PlayerRow]:
        return parse_players(self._book.worksheet(config.PLAYERS_TAB).get_values("A1:C"))

    def find_training(self, iso_date: str, type_: str) -> TrainingRow | None:
        """The Training row for this date and type, or None.

        Looked up fresh before every write: rows move when others are deleted,
        and a retry after a write that actually succeeded (the reply was lost)
        must find that row rather than add a second one."""
        for row in self.training():
            if row.date == iso_date and row.type == type_:
                return row
        return None

    def update_training(self, row: int, iso_date: str, type_: str, names: list[str]):
        self._book.worksheet(config.TRAINING_TAB).update(
            range_name=f"A{row}:D{row}",
            values=[[to_uk_date(iso_date), type_, count_formula(row), ", ".join(names)]],
            value_input_option="USER_ENTERED")

    def delete_training(self, row: int):
        self._book.worksheet(config.TRAINING_TAB).delete_rows(row)

    def add_player(self, name: str, team: str, iso_join_date: str) -> int:
        """Add a Player Tracking row: copy the last row (formulas, checkboxes,
        formats), then overwrite only the input columns."""
        ws = self._book.worksheet(config.PLAYERS_TAB)
        last = len(ws.col_values(1))
        new = last + 1
        if new > ws.row_count:
            ws.add_rows(10)
        self._book.batch_update({"requests": [{"copyPaste": {
            "source": {"sheetId": ws.id, "startRowIndex": last - 1, "endRowIndex": last,
                       "startColumnIndex": 0, "endColumnIndex": ws.col_count},
            "destination": {"sheetId": ws.id, "startRowIndex": new - 1, "endRowIndex": new,
                            "startColumnIndex": 0, "endColumnIndex": ws.col_count},
            "pasteType": "PASTE_NORMAL"}}]})
        # Inputs: name, team, join date, starting balance; sign-on and curry
        # unticked; PAYG; Last Chased cleared. The treasurer adjusts these.
        ws.batch_update([
            {"range": f"A{new}:D{new}", "values": [[name, team, to_uk_date(iso_join_date), 0]]},
            {"range": f"F{new}", "values": [[False]]},
            {"range": f"H{new}", "values": [[False]]},
            {"range": f"J{new}", "values": [["PAYG"]]},
            {"range": f"AA{new}", "values": [[""]]},
        ], value_input_option="USER_ENTERED")
        return new

    def player_names(self) -> set[str]:
        return {p.name for p in self.players()}

    def append_training(self, iso_date: str, type_: str, names: list[str]) -> int:
        """Write one session below the last used row. Returns the row number."""
        ws = self._book.worksheet(config.TRAINING_TAB)
        row = len(ws.col_values(1)) + 1
        ws.update(range_name=f"A{row}:D{row}",
                  values=[[to_uk_date(iso_date), type_, count_formula(row), ", ".join(names)]],
                  value_input_option="USER_ENTERED")
        return row
