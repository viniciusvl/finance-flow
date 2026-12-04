"""Planilha excluída: avisar a pessoa e oferecer criar de novo. Esqueleto: implementação na T29."""

CALLBACK_RECRIAR = "planilha:recriar"
CALLBACK_MANTER = "planilha:manter"


def planilha_excluida_keyboard() -> dict:
    raise NotImplementedError("T29")


def handles(data: str) -> bool:
    raise NotImplementedError("T29")


class SheetRecovery:
    def __init__(self, *args: object, **kwargs: object) -> None:
        raise NotImplementedError("T29")
