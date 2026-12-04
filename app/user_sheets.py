"""Writer e leitura na planilha de cada usuário. Esqueleto: implementação na task T25."""


class SheetNotCreated(Exception):
    pass


class SheetMissing(Exception):
    pass


class UserSheets:
    def __init__(self, *args: object, **kwargs: object) -> None:
        raise NotImplementedError("T25")
