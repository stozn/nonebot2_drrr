"""Log only trusted formatting, never interpret remote text as Loguru tags."""

from nonebot.utils import escape_tag, logger_wrapper

_write = logger_wrapper("Drrr")


def log(level: str, message: str, *args: object, exception: BaseException | None = None) -> None:
    text = message % args if args else message
    _write(level, escape_tag(text), exception if isinstance(exception, Exception) else None)
