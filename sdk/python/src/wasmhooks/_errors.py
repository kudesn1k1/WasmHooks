class HookMisuseError(Exception):
    """The data plane rejected the call itself: a bug or a setup mistake on
    the operator's side (400, 401, 404, 413). Raised only with
    raise_on_misuse=True; otherwise the call returns the default."""

    def __init__(self, status: int, title: str, detail: str | None) -> None:
        super().__init__(f"{status} {title}" + (f": {detail}" if detail else ""))
        self.status = status
        self.title = title
        self.detail = detail
