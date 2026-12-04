"""Access token válido por usuário, com renovação. Esqueleto: implementação na task T22."""


class ReconnectRequired(Exception):
    pass


class CredentialProvider:
    def __init__(self, *args: object, **kwargs: object) -> None:
        raise NotImplementedError("T22")
