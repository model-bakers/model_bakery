import datetime
import decimal
import importlib
import inspect
import itertools
import warnings
from collections.abc import Callable
from types import ModuleType
from typing import Any

from django.apps import apps

from .timezone import tz_aware

__all__ = ["import_from_str", "get_calling_module", "seq"]


def import_from_str(import_string: Callable | str | None) -> Any:
    """Import an object defined as import if it is an string.

    If `import_string` follows the format `path.to.module.object_name`,
    this method imports it; else it just return the object.
    """
    if isinstance(import_string, str):
        path, field_name = import_string.rsplit(".", 1)

        if apps:
            model = apps.all_models.get(path, {}).get(field_name.lower())
            if model:
                return model

        module = importlib.import_module(path)
        return getattr(module, field_name)

    return import_string


def get_calling_module(levels_back: int) -> ModuleType | None:
    """Get the module some number of stack frames back from the current one.

    Make sure to account for the number of frames between the "calling" code
    and the one that calls this function.

    Args:
        levels_back (int): Number of stack frames back from the current

    Returns:
        (ModuleType): the module from which the code was called
    """
    frame = inspect.stack()[levels_back + 1][0]
    return inspect.getmodule(frame)


def _seq_datetime(
    value: datetime.datetime | datetime.date | datetime.time,
    increment_by: int | float | decimal.Decimal | datetime.timedelta,
):
    if not isinstance(increment_by, datetime.timedelta):
        raise TypeError("datetime values require a timedelta increment_by")
    if type(value) is datetime.date:
        date: datetime.datetime = datetime.datetime.combine(
            value, datetime.datetime.now().time()
        )
    elif type(value) is datetime.time:
        date = datetime.datetime.combine(datetime.date.today(), value)
    elif isinstance(value, datetime.datetime):
        date = value
    else:
        raise TypeError("Unexpected value type")

    epoch_datetime = datetime.datetime(1970, 1, 1, tzinfo=date.tzinfo)
    start_seconds = (date - epoch_datetime).total_seconds()
    increment_seconds = increment_by.total_seconds()
    for n in itertools.count(increment_seconds, increment_seconds):
        series_date = tz_aware(
            datetime.datetime.fromtimestamp(start_seconds + n, tz=datetime.UTC)
        )

        if series_date.tzinfo and date.tzinfo:
            # The series runs on the wall clock of the start value
            series_date = series_date.replace(tzinfo=date.tzinfo)

        if type(value) is datetime.time:
            yield series_date.time()
        elif type(value) is datetime.date:
            yield series_date.date()
        else:
            yield series_date


def seq(
    value,
    increment_by: int | float | decimal.Decimal | datetime.timedelta = 1,
    start: int | float | None = None,
    suffix=None,
):
    """Generate a sequence of values based on a running count.

    This function can be used to generate sequences of `int`, `float`,
    `datetime`, `date`, `time`, or `str`: whatever the `type` is of the
    provided `value`.

    Args:
        value (object): the value at which to begin generation (this will
            be ignored for types `datetime`, `date`, and `time`)
        increment_by (`int` or `float` or `decimal.Decimal` or `datetime.timedelta`, optional):
            the amount by which to increment for each generated value (defaults to `1`)
        start (`int` or `float`, optional): the value at which the sequence
            will begin to add to `value` (if `value` is a `str`, `start` will
            be appended to it)
        suffix (`str`, optional): for `str` `value` sequences, this will be
            appended to the end of each generated value (after the counting
            value is appended)

    Returns:
        object: generated values for sequential data
    """
    _validate_sequence_parameters(value, increment_by, start, suffix)

    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        yield from _seq_datetime(value, increment_by)
    else:
        if isinstance(increment_by, datetime.timedelta):
            raise TypeError("non-datetime values do not support timedelta increment_by")
        for n in itertools.count(
            increment_by if start is None else start, increment_by
        ):
            if suffix:
                yield value + str(n) + suffix
            else:
                yield value + type(value)(n)


def _validate_sequence_parameters(value, increment_by, start, suffix) -> None:
    if suffix:
        if not isinstance(suffix, str):
            raise TypeError("Sequences suffix can only be a string")

        if not isinstance(value, str):
            raise TypeError("Sequences with suffix can only be used with text values")

    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        if not isinstance(increment_by, datetime.timedelta):
            raise TypeError(
                "Sequences with values datetime.datetime, datetime.date and datetime.time, "
                "incremente_by must be a datetime.timedelta."
            )

        if start:
            warnings.warn(
                "start parameter is ignored when using seq with date, time or datetime objects",
                stacklevel=1,
            )
