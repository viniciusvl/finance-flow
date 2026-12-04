"""Cria a planilha do usuário no Drive dele (Sheets API). Esqueleto: implementação na T24."""

SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"
TITULO_PADRAO = "Controle de gastos"
ENUM_VALORES: dict[str, list[str]] = {}


def sheet_url(sheet_id: str) -> str:
    raise NotImplementedError("T24")


def build_create_body(schema: object, titulo: str, timezone: str) -> dict:
    raise NotImplementedError("T24")


def build_format_requests(schema: object, sheet_gid: int) -> list[dict]:
    raise NotImplementedError("T24")


class SheetCreator:
    def __init__(self, *args: object, **kwargs: object) -> None:
        raise NotImplementedError("T24")
